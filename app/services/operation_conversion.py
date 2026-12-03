"""Lossless legacy envelopes and conservative typed operation projections."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, TypeAlias, cast

from app.media_identity import playback_source
from app.operations import (
    ActivityObservation,
    CollectionItem,
    CollectionWrite,
    EndpointReference,
    HistoryItem,
    HistoryWrite,
    MediaIdentity,
    NativeMediaReference,
    OperationContext,
    OperationIdentity,
    OperationOrigin,
    OperationPayload,
    OperationProvenance,
    OperationTiming,
    PlaybackSessionReference,
    ProgressChange,
    ProviderIdentifier,
    RatingItem,
    RatingWrite,
    RecordReference,
    TimeValue,
    UnknownOperation,
    WatchlistChange,
)

if TYPE_CHECKING:
    from app.plex_parser import ParsedMedia

JsonValue: TypeAlias = str | int | float | bool | None | list["JsonValue"] | dict[str, "JsonValue"]


@dataclass(frozen=True)
class JsonSnapshot:
    """Copy legacy JSON without sharing mutable inputs or exposing values in repr."""

    _encoded: str = field(repr=False)

    @classmethod
    def capture(cls, value: Mapping[str, Any]) -> JsonSnapshot:
        return cls(json.dumps(dict(value)))

    def to_record(self) -> dict[str, Any]:
        return cast(dict[str, Any], json.loads(self._encoded))


@dataclass(frozen=True)
class LegacyActivityOperation:
    context: OperationContext
    _record: JsonSnapshot = field(repr=False)

    def to_record(self) -> dict[str, Any]:
        return self._record.to_record()


@dataclass(frozen=True)
class LegacyQueueOperation:
    context: OperationContext
    projection_complete: bool
    _record: JsonSnapshot = field(repr=False)

    def to_record(self) -> dict[str, Any]:
        return self._record.to_record()

    def to_payload(self) -> JsonValue:
        """Return the original provider request, never rebuild it from projected facts."""
        return cast(JsonValue, self._record.to_record().get("payload"))


def _text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _identifier(value: object) -> str | None:
    return str(value) if isinstance(value, (str, int)) and not isinstance(value, bool) else None


def _integer(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _number(value: object) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _time(value: object) -> TimeValue | None:
    return value if isinstance(value, (str, int, float)) and not isinstance(value, bool) else None


def _object(value: object) -> Mapping[str, Any]:
    return cast(Mapping[str, Any], value) if isinstance(value, dict) else {}


def _ids(value: object) -> tuple[ProviderIdentifier, ...]:
    result = []
    for name, raw in _object(value).items():
        identifier = _identifier(raw)
        if isinstance(name, str) and name.strip() and identifier is not None and identifier.strip():
            result.append(ProviderIdentifier(name.strip().lower(), identifier.strip()))
    return tuple(result)


def _media(
    data: Mapping[str, Any],
    media_type: str | None = None,
    *,
    series: Mapping[str, Any] | None = None,
    season: int | None = None,
    native_source: EndpointReference | None = None,
) -> MediaIdentity:
    kind = media_type if media_type is not None else _text(data.get("media_type"))
    native_id = _identifier(data.get("rating_key"))
    native = None
    if native_id is not None:
        native = NativeMediaReference(
            native_source.service if native_source else _text(data.get("server_type")),
            native_source.instance if native_source else None,
            native_id,
        )
    return MediaIdentity(
        media_type=kind,
        ids=_ids(data.get("ids")),
        series_ids=_ids(series.get("ids")) if series is not None else (),
        season=season if season is not None else _integer(data.get("season")),
        episode=_integer(data.get("episode", data.get("number") if kind == "episode" else None)),
        native=native,
        title=_text(data.get("title")),
        year=_integer(data.get("year")),
    )


def observation_from_media(
    media: ParsedMedia,
    *,
    operation_id: str | None = None,
    event_id: str | None = None,
    recorded_at: TimeValue | None = None,
    occurred_at: TimeValue | None = None,
    source: EndpointReference | None = None,
    playback: PlaybackSessionReference | None = None,
    provenance: OperationProvenance | None = None,
    action: str | None = None,
) -> OperationContext:
    """Build an activity observation, without treating it as a planned outbound write."""
    reported = playback_source(media.server_type, media.username, media.player, media.device, media.raw_payload)
    endpoint = source or EndpointReference(media.server_type, media.username, reported.reference.source.instance)
    # Local tracker routing continues to use the parsed profile name. Keep the
    # optional upstream account and session in their own reference.
    if playback is None and reported.reference.scoped_key is not None:
        playback = reported.reference
    identity = _media(
        {
            "media_type": media.media_type,
            "ids": media.ids,
            "title": media.title,
            "year": media.year,
            "season": media.season,
            "episode": media.episode,
            "rating_key": media.rating_key,
        },
        native_source=endpoint,
    )
    return OperationContext(
        identity=OperationIdentity(operation_id, event_id),
        action=action,
        payload=ActivityObservation(identity, media.progress),
        source=endpoint,
        timing=OperationTiming(occurred_at=occurred_at, recorded_at=recorded_at),
        playback=playback,
        provenance=provenance or OperationProvenance(OperationOrigin.ACTIVITY, media.event),
    )


def from_activity_record(
    record: Mapping[str, Any],
    *,
    namespace: str | None = None,
    source: EndpointReference | None = None,
    playback: PlaybackSessionReference | None = None,
    occurred_at: TimeValue | None = None,
) -> LegacyActivityOperation:
    snapshot = JsonSnapshot.capture(record)
    row = snapshot.to_record()
    event_id, operation_id = _text(row.get("event_id")), _text(row.get("operation_id"))
    media = dict(_object(row.get("media_payload")))
    media.setdefault("media_type", row.get("type"))
    media.setdefault("title", row.get("title"))
    endpoint = source or EndpointReference(_text(row.get("server")), _text(row.get("user")))
    progress = row.get("progress")
    observation_progress = progress if isinstance(progress, str) else _number(progress)
    context = OperationContext(
        identity=OperationIdentity(
            operation_id or event_id, event_id, RecordReference("activity", event_id, namespace)
        ),
        action=_text(row.get("action")),
        payload=ActivityObservation(_media(media, native_source=endpoint), observation_progress),
        source=endpoint,
        timing=OperationTiming(occurred_at=occurred_at, recorded_at=_time(row.get("timestamp"))),
        playback=playback,
        provenance=OperationProvenance(OperationOrigin.ACTIVITY, _text(row.get("event"))),
    )
    return LegacyActivityOperation(context, snapshot)


def _entries(payload: Mapping[str, Any]) -> tuple[list[tuple[MediaIdentity, Mapping[str, Any]]], bool]:
    """Project all explicit batch members; preserve malformed/unmodeled parts in the envelope."""
    result: list[tuple[MediaIdentity, Mapping[str, Any]]] = []
    complete = True
    found = False
    for key, kind in [("movies", "movie"), ("episodes", "episode"), ("shows", "show")]:
        if key not in payload:
            continue
        found = True
        values = payload[key]
        if not isinstance(values, list):
            complete = False
            continue
        for raw in values:
            if not isinstance(raw, dict):
                complete = False
                continue
            item = _object(raw)
            if kind != "show" or "seasons" not in item:
                result.append((_media(item, kind), item))
                continue
            seasons = item["seasons"]
            if not isinstance(seasons, list):
                complete = False
                continue
            for raw_season in seasons:
                if not isinstance(raw_season, dict):
                    complete = False
                    continue
                season = _object(raw_season)
                number = _integer(season.get("number"))
                if "episodes" not in season:
                    result.append((_media(season, "season", series=item, season=number), season))
                    continue
                episodes = season["episodes"]
                if not isinstance(episodes, list):
                    complete = False
                    continue
                for raw_episode in episodes:
                    if not isinstance(raw_episode, dict):
                        complete = False
                        continue
                    episode = _object(raw_episode)
                    result.append((_media(episode, "episode", series=item, season=number), episode))
    return result, complete and found and not (set(payload) - {"movies", "episodes", "shows"})


def _queue_payload(event_type: str | None, raw: object) -> tuple[OperationPayload, bool]:
    data = _object(raw)
    if event_type in {"scrobble_start", "scrobble_pause", "scrobble_stop"}:
        phase = cast(Literal["start", "pause", "stop"], event_type.removeprefix("scrobble_"))
        item: MediaIdentity | None = None
        if isinstance(data.get("episode"), dict):
            item = _media(_object(data["episode"]), "episode", series=_object(data.get("show")))
        elif isinstance(data.get("movie"), dict):
            item = _media(_object(data["movie"]), "movie")
        complete = item is not None and not (
            isinstance(data.get("movie"), dict) and isinstance(data.get("episode"), dict)
        )
        return ProgressChange(item, phase, _number(data.get("progress"))), complete
    if event_type == "simkl_sync_history":
        raw_media = data.get("media")
        if not isinstance(raw_media, dict):
            return HistoryWrite(()), False
        return HistoryWrite((HistoryItem(_media(raw_media), _time(data.get("watched_at"))),)), bool(raw_media)
    if event_type not in {"sync_history", "sync_ratings", "sync_collection", "sync_watchlist"}:
        return UnknownOperation(event_type), False
    entries, complete = _entries(data)
    if event_type == "sync_history":
        return HistoryWrite(
            tuple(HistoryItem(media, _time(item.get("watched_at"))) for media, item in entries)
        ), complete
    if event_type == "sync_ratings":
        return RatingWrite(
            tuple(
                RatingItem(media, _number(item.get("rating")), _time(item.get("rated_at"))) for media, item in entries
            )
        ), complete
    if event_type == "sync_collection":
        return CollectionWrite(
            tuple(CollectionItem(media, _time(item.get("collected_at"))) for media, item in entries)
        ), complete
    return WatchlistChange(tuple(media for media, _ in entries)), complete


def source_facts_from_media(
    media: ParsedMedia,
    *,
    service: str | None = None,
    occurred_at: TimeValue | None = None,
) -> dict[str, Any]:
    """Keep explicit source facts independently of tracker routing and payloads."""
    service = service or media.server_type
    endpoint = EndpointReference(service)
    session_id = None
    if service in {"plex", "jellyfin", "emby"}:
        reported = playback_source(service, media.username, media.player, media.device, media.raw_payload)
        endpoint = reported.reference.source
        session_id = reported.reference.session_id
    return {
        "service": endpoint.service,
        "account": endpoint.account,
        "instance": endpoint.instance,
        "session_id": session_id,
        "occurred_at": occurred_at,
        "original_event": media.event,
        "source_profile": media.username if service in {"plex", "jellyfin", "emby", "standalone"} else None,
    }


def source_from_facts(saved: Mapping[str, Any]) -> EndpointReference:
    """Decode the original source without falling back to the delivery account."""
    return EndpointReference(
        _text(saved.get("service")), _identifier(saved.get("account")), _identifier(saved.get("instance"))
    )


def saved_observation_context(media: ParsedMedia, saved: Mapping[str, Any]) -> OperationContext:
    source = source_from_facts(saved)
    return observation_from_media(
        media,
        source=source,
        playback=PlaybackSessionReference(_identifier(saved.get("session_id")), source),
        occurred_at=_time(saved.get("occurred_at")),
        provenance=OperationProvenance(OperationOrigin.ACTIVITY, _text(saved.get("original_event"))),
    )


def from_queue_record(
    record: Mapping[str, Any],
    *,
    namespace: str | None = None,
    source: EndpointReference | None = None,
    playback: PlaybackSessionReference | None = None,
    occurred_at: TimeValue | None = None,
    source_context: Mapping[str, Any] | None = None,
) -> LegacyQueueOperation:
    snapshot = JsonSnapshot.capture(record)
    row = snapshot.to_record()
    event_type = _text(row.get("event_type"))
    event_id, operation_id = _text(row.get("event_id")), _text(row.get("operation_id"))
    payload, complete = _queue_payload(event_type, row.get("payload"))
    if event_type == "simkl_sync_history":
        tracker = "simkl"
    elif event_type in {
        "scrobble_start",
        "scrobble_pause",
        "scrobble_stop",
        "sync_history",
        "sync_ratings",
        "sync_collection",
        "sync_watchlist",
    }:
        tracker = "trakt"
    else:
        tracker = None
    saved = source_context or {}
    saved_source = source_from_facts(saved)
    session_id = _identifier(saved.get("session_id"))
    if playback is None and session_id:
        playback = PlaybackSessionReference(session_id, saved_source)
    context = OperationContext(
        identity=OperationIdentity(
            operation_id or event_id, event_id, RecordReference("queue", _identifier(row.get("id")), namespace)
        ),
        action=event_type,
        payload=payload,
        source=source or saved_source,
        destinations=(EndpointReference(tracker, "default" if tracker == "simkl" else _text(row.get("username"))),)
        if tracker
        else (),
        timing=OperationTiming(
            occurred_at=occurred_at if occurred_at is not None else _time(saved.get("occurred_at")),
            queued_at=_time(row.get("created_at")),
        ),
        playback=playback,
        provenance=OperationProvenance(
            OperationOrigin.QUEUE,
            _text(saved.get("original_event")),
            source_profile=_text(saved.get("source_profile")),
        ),
    )
    return LegacyQueueOperation(context, complete, snapshot)
