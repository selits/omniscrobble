"""Immutable operation facts, independent of HTTP, persistence and tracker clients."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import ClassVar, Literal, TypeAlias

TimeValue: TypeAlias = str | int | float


class OperationKind(str, Enum):
    OBSERVATION = "observation"
    PROGRESS = "progress"
    HISTORY = "history"
    RATING = "rating"
    COLLECTION = "collection"
    WATCHLIST = "watchlist"
    HISTORY_REMOVAL = "history_removal"
    UNKNOWN = "unknown"


class OperationOrigin(str, Enum):
    UNKNOWN = "unknown"
    ACTIVITY = "activity"
    LIVE = "live"
    MANUAL = "manual"
    REPLAY = "replay"
    QUEUE = "queue"
    HEARTBEAT = "heartbeat"
    HOUSEHOLD = "household"
    RECONCILIATION = "reconciliation"
    MIRROR = "mirror"
    EXPORT = "export"


@dataclass(frozen=True)
class RecordReference:
    collection: Literal["activity", "queue"]
    key: str | None = field(default=None, repr=False)
    namespace: str | None = field(default=None, repr=False)

    @property
    def scoped_key(self) -> tuple[str, str, str] | None:
        """A local row ID alone cannot identify a record across separate stores."""
        if self.namespace and self.key:
            return self.namespace, self.collection, self.key
        return None


@dataclass(frozen=True)
class OperationIdentity:
    operation_id: str | None = field(default=None, repr=False)
    event_id: str | None = field(default=None, repr=False)
    record: RecordReference | None = None


@dataclass(frozen=True)
class EndpointReference:
    """Service and local routing account; instance is an explicit stable identifier."""

    service: str | None = None
    account: str | None = field(default=None, repr=False)
    instance: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class ProviderIdentifier:
    provider: str
    value: str = field(repr=False)


@dataclass(frozen=True)
class NativeMediaReference:
    service: str | None = None
    instance: str | None = field(default=None, repr=False)
    item_id: str | None = field(default=None, repr=False)

    @property
    def scoped_key(self) -> tuple[str, str, str] | None:
        if self.service and self.instance and self.item_id:
            return self.service, self.instance, self.item_id
        return None


@dataclass(frozen=True)
class MediaIdentity:
    """Provider IDs and episode scope; display titles never imply an identity match."""

    media_type: str | None = None
    ids: tuple[ProviderIdentifier, ...] = ()
    series_ids: tuple[ProviderIdentifier, ...] = ()
    season: int | None = None
    episode: int | None = None
    native: NativeMediaReference | None = None
    title: str | None = field(default=None, repr=False)
    year: int | None = None


@dataclass(frozen=True)
class PlaybackSessionReference:
    session_id: str | None = field(default=None, repr=False)
    source: EndpointReference = field(default_factory=EndpointReference)
    player: str | None = field(default=None, repr=False)
    device: str | None = field(default=None, repr=False)
    player_id: str | None = field(default=None, repr=False)
    native_item_id: str | None = field(default=None, repr=False)

    @property
    def scoped_key(self) -> tuple[str, str, str, str] | None:
        if self.session_id and self.source.service and self.source.instance and self.source.account:
            return self.source.service, self.source.instance, self.source.account, self.session_id
        return None


@dataclass(frozen=True)
class OperationTiming:
    """Keep occurrence, observation and queue time separate, in their original representation."""

    occurred_at: TimeValue | None = None
    recorded_at: TimeValue | None = None
    queued_at: TimeValue | None = None


@dataclass(frozen=True)
class OperationProvenance:
    origin: OperationOrigin = OperationOrigin.UNKNOWN
    original_event: str | None = None
    entrypoint: str | None = None
    parent_operation_id: str | None = field(default=None, repr=False)
    source_profile: str | None = field(default=None, repr=False)
    playback_ended: bool = False
    explicit_playback_start: bool = False
    explicit_playback_end: TimeValue | None = None
    observed_playback_start: bool = False


@dataclass(frozen=True)
class ActivityObservation:
    media: MediaIdentity
    progress: float | str | None = None
    kind: ClassVar[OperationKind] = OperationKind.OBSERVATION


@dataclass(frozen=True)
class ProgressChange:
    media: MediaIdentity | None
    phase: Literal["start", "pause", "stop"]
    progress: float | None
    kind: ClassVar[OperationKind] = OperationKind.PROGRESS


@dataclass(frozen=True)
class HistoryItem:
    media: MediaIdentity
    watched_at: TimeValue | None = None


@dataclass(frozen=True)
class HistoryWrite:
    items: tuple[HistoryItem, ...]
    kind: ClassVar[OperationKind] = OperationKind.HISTORY


@dataclass(frozen=True)
class RatingItem:
    media: MediaIdentity
    rating: float | None
    rated_at: TimeValue | None = None


@dataclass(frozen=True)
class RatingWrite:
    items: tuple[RatingItem, ...]
    kind: ClassVar[OperationKind] = OperationKind.RATING


@dataclass(frozen=True)
class CollectionItem:
    media: MediaIdentity
    collected_at: TimeValue | None = None


@dataclass(frozen=True)
class CollectionWrite:
    items: tuple[CollectionItem, ...]
    kind: ClassVar[OperationKind] = OperationKind.COLLECTION


@dataclass(frozen=True)
class WatchlistChange:
    items: tuple[MediaIdentity, ...]
    intent: Literal["add", "remove"] = "add"
    kind: ClassVar[OperationKind] = OperationKind.WATCHLIST


@dataclass(frozen=True)
class HistoryRemoval:
    items: tuple[MediaIdentity, ...]
    kind: ClassVar[OperationKind] = OperationKind.HISTORY_REMOVAL


@dataclass(frozen=True)
class UnknownOperation:
    name: str | None = field(default=None, repr=False)
    kind: ClassVar[OperationKind] = OperationKind.UNKNOWN


OperationPayload: TypeAlias = (
    ActivityObservation
    | ProgressChange
    | HistoryWrite
    | RatingWrite
    | CollectionWrite
    | WatchlistChange
    | HistoryRemoval
    | UnknownOperation
)


@dataclass(frozen=True)
class OperationContext:
    identity: OperationIdentity
    action: str | None
    payload: OperationPayload
    source: EndpointReference = field(default_factory=EndpointReference)
    destinations: tuple[EndpointReference, ...] = ()
    timing: OperationTiming = field(default_factory=OperationTiming)
    playback: PlaybackSessionReference | None = None
    provenance: OperationProvenance = field(default_factory=OperationProvenance)
    # None is implicit selection; () is an explicitly supplied empty selection.
    selected_trackers: tuple[str, ...] | None = None

    @property
    def kind(self) -> OperationKind:
        return self.payload.kind

    @property
    def media(self) -> tuple[MediaIdentity, ...]:
        payload = self.payload
        if isinstance(payload, (ActivityObservation, ProgressChange)):
            return (payload.media,) if payload.media is not None else ()
        if isinstance(payload, (HistoryWrite, RatingWrite, CollectionWrite)):
            return tuple(item.media for item in payload.items)
        if isinstance(payload, (WatchlistChange, HistoryRemoval)):
            return payload.items
        return ()
