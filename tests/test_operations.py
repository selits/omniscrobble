"""Operation facts and legacy conversion contracts, including real replay boundaries."""

from copy import deepcopy
from dataclasses import FrozenInstanceError, replace
from datetime import datetime
from unittest.mock import AsyncMock, Mock

import pytest

from app.operations import (
    ActivityObservation,
    CollectionWrite,
    EndpointReference,
    HistoryItem,
    HistoryRemoval,
    HistoryWrite,
    MediaIdentity,
    NativeMediaReference,
    OperationContext,
    OperationIdentity,
    OperationKind,
    OperationOrigin,
    OperationProvenance,
    OperationTiming,
    PlaybackSessionReference,
    ProgressChange,
    ProviderIdentifier,
    RatingWrite,
    RecordReference,
    UnknownOperation,
    WatchlistChange,
)
from app.plex_parser import ParsedMedia
from app.services import queue_manager as queue_module
from app.services.operation_conversion import from_activity_record, from_queue_record, observation_from_media
from app.services.queue_manager import QueueManager

STAMP = "2024-02-03T04:05:06.123456-07:00"


def row(event_type="sync_history", payload=None, **kwargs):
    value = {
        "id": 4,
        "username": "partner",
        "event_id": "event-fixture",
        "event_type": event_type,
        "payload": {"movies": [{"ids": {"imdb": "tt1234567"}, "watched_at": STAMP}]} if payload is None else payload,
        "created_at": 123456,
        "retry_count": 2,
        "last_error": "fixture upstream failure",
        "status": "pending",
    }
    value.update(kwargs)
    return value


def media(**kwargs):
    values = dict(event="media.scrobble", username="casey", media_type="movie", title="Fixture film", ids={"tmdb": 7})
    values.update(kwargs)
    return ParsedMedia(**values)


@pytest.mark.parametrize("kind", list(OperationKind))
def test_payload_variants_and_media_are_explicit_and_frozen(kind):
    item = MediaIdentity("movie", (ProviderIdentifier("imdb", "tt1234567"),))
    payloads = {
        OperationKind.OBSERVATION: ActivityObservation(item),
        OperationKind.PROGRESS: ProgressChange(item, "stop", 80.0),
        OperationKind.HISTORY: HistoryWrite((HistoryItem(item, STAMP),)),
        OperationKind.RATING: RatingWrite(()),
        OperationKind.COLLECTION: CollectionWrite(()),
        OperationKind.WATCHLIST: WatchlistChange((item,), "remove"),
        OperationKind.HISTORY_REMOVAL: HistoryRemoval((item,)),
        OperationKind.UNKNOWN: UnknownOperation("future-operation"),
    }
    context = OperationContext(OperationIdentity("op", "event"), "supplied-action", payloads[kind])
    assert context.kind == kind
    assert context.media == (
        (item,)
        if kind
        in {
            OperationKind.OBSERVATION,
            OperationKind.PROGRESS,
            OperationKind.HISTORY,
            OperationKind.WATCHLIST,
            OperationKind.HISTORY_REMOVAL,
        }
        else ()
    )
    with pytest.raises(FrozenInstanceError):
        context.action = "changed"
    assert replace(context, selected_trackers=()).selected_trackers != context.selected_trackers


@pytest.mark.parametrize("origin", list(OperationOrigin))
def test_new_context_preserves_explicit_identity_source_destination_time_session_and_provenance(origin):
    source = EndpointReference("jellyfin", "casey", "server-instance-a")
    playback = PlaybackSessionReference("session-42", source, "Living room", "device-42")
    context = OperationContext(
        identity=OperationIdentity("operation-original", "event-original"),
        action="history",
        payload=HistoryWrite((HistoryItem(MediaIdentity("episode", season=0, episode=0), STAMP),)),
        source=source,
        destinations=(EndpointReference("trakt", "partner"), EndpointReference("simkl", "primary")),
        timing=OperationTiming(occurred_at=STAMP, recorded_at="2024-02-04 05:06:07", queued_at=123),
        playback=playback,
        provenance=OperationProvenance(origin, "media.scrobble", "api_scrobble", "parent-operation"),
        selected_trackers=("trakt", "simkl"),
    )
    assert context.identity.operation_id == "operation-original" and context.identity.event_id == "event-original"
    assert context.timing.occurred_at == STAMP and context.payload.items[0].watched_at == STAMP
    assert context.playback.scoped_key == ("jellyfin", "server-instance-a", "casey", "session-42")
    assert context.provenance.origin is origin and context.provenance.parent_operation_id == "parent-operation"
    assert context.destinations[0].account == "partner" and context.media[0].season == 0


@pytest.mark.parametrize("missing", ["service", "instance", "account", "session"])
def test_session_scope_never_invents_missing_identity(missing):
    source = EndpointReference(
        None if missing == "service" else "plex",
        None if missing == "account" else "casey",
        None if missing == "instance" else "server-a",
    )
    session = PlaybackSessionReference(None if missing == "session" else "session", source, "player", "device")
    assert session.scoped_key is None


def test_native_and_record_scope_do_not_merge_local_ids_across_apps():
    assert NativeMediaReference("plex", None, "7").scoped_key is None
    assert (
        NativeMediaReference("plex", "first", "7").scoped_key != NativeMediaReference("plex", "second", "7").scoped_key
    )
    assert RecordReference("queue", "1").scoped_key is None
    assert RecordReference("queue", "1", "first").scoped_key != RecordReference("queue", "1", "second").scoped_key
    assert RecordReference("queue", "1", "first").scoped_key != RecordReference("activity", "1", "first").scoped_key


@pytest.mark.parametrize(
    "event_type,expected",
    [
        ("scrobble_start", OperationKind.PROGRESS),
        ("scrobble_pause", OperationKind.PROGRESS),
        ("scrobble_stop", OperationKind.PROGRESS),
        ("sync_history", OperationKind.HISTORY),
        ("simkl_sync_history", OperationKind.HISTORY),
        ("sync_ratings", OperationKind.RATING),
        ("sync_collection", OperationKind.COLLECTION),
        ("sync_watchlist", OperationKind.WATCHLIST),
        ("future_command", OperationKind.UNKNOWN),
    ],
)
def test_queue_kind_account_and_lossless_envelope_conversion(event_type, expected):
    payload = {
        "movies": [
            {
                "ids": {"tmdb": 7},
                "watched_at": STAMP,
                "rating": 9,
                "rated_at": STAMP,
                "collected_at": STAMP,
                "extension": {"version": 8},
            }
        ]
    }
    if event_type.startswith("scrobble_"):
        payload = {"movie": {"ids": {"tmdb": 7}}, "progress": 98.25, "app_version": "legacy"}
    elif event_type == "simkl_sync_history":
        payload = {"media": media().model_dump(mode="json"), "watched_at": STAMP}
    source = row(event_type, payload, unknown_extension={"future": [None, False, 2.5]})
    operation = from_queue_record(source, namespace="owned-queue")
    assert operation.context.kind == expected
    assert operation.context.action == event_type
    assert operation.to_record() == source and operation.to_payload() == payload
    assert operation.context.identity.operation_id == operation.context.identity.event_id == "event-fixture"
    assert operation.context.identity.record.scoped_key == ("owned-queue", "queue", "4")
    assert operation.context.timing.queued_at == 123456 and operation.context.timing.occurred_at is None
    if expected is OperationKind.UNKNOWN:
        assert not operation.context.destinations and not operation.projection_complete
    else:
        assert operation.context.destinations == (
            EndpointReference(
                "simkl" if event_type == "simkl_sync_history" else "trakt",
                "default" if event_type == "simkl_sync_history" else "partner",
            ),
        )
        assert operation.projection_complete


def test_batch_preserves_every_movie_direct_episode_show_and_season_without_defaulting_coordinates():
    payload = {
        "movies": [{"ids": {"imdb": "tt1234567"}, "watched_at": STAMP}],
        "episodes": [{"ids": {"tvdb": 12}, "watched_at": "2020-01-01T00:00:00Z"}],
        "shows": [
            {
                "ids": {"tvdb": 99},
                "watched_at": "parent-time",
                "seasons": [
                    {"number": 0, "episodes": [{"number": 0, "watched_at": STAMP}, {"number": 1}]},
                    {"number": 2, "collected_at": "season-time"},
                ],
            },
            {"ids": {"trakt": 101}, "watched_at": "show-time"},
        ],
    }
    operation = from_queue_record(row(payload=payload))
    assert operation.projection_complete and len(operation.context.media) == 6
    movie, direct, special, episode, season, show = operation.context.media
    assert movie.ids[0] == ProviderIdentifier("imdb", "tt1234567")
    assert direct.ids[0] == ProviderIdentifier("tvdb", "12") and direct.season is None
    assert (special.season, special.episode) == (0, 0)
    assert special.series_ids == (ProviderIdentifier("tvdb", "99"),) and not special.ids
    assert (episode.season, episode.episode) == (0, 1)
    assert (season.media_type, season.season, season.episode) == ("season", 2, None)
    assert show.media_type == "show" and show.ids == (ProviderIdentifier("trakt", "101"),)
    assert [item.watched_at for item in operation.context.payload.items] == [
        STAMP,
        "2020-01-01T00:00:00Z",
        STAMP,
        None,
        None,
        "show-time",
    ]
    assert operation.to_payload() == payload


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"movies": "invalid"},
        {"movies": [None]},
        {"shows": [None]},
        {"shows": [{"seasons": None}]},
        {"shows": [{"seasons": [None]}]},
        {"shows": [{"seasons": [{"episodes": None}]}]},
        {"shows": [{"seasons": [{"episodes": [None]}]}]},
        {"movies": [], "future_media_section": [{"id": 7}]},
    ],
)
def test_partial_or_malformed_batches_are_flagged_and_never_rewritten(payload):
    operation = from_queue_record(row(payload=payload))
    assert not operation.projection_complete
    assert operation.to_payload() == payload


@pytest.mark.parametrize("raw", [None, [], "opaque", 7, False])
def test_non_object_provider_payloads_survive_conversion(raw):
    source = row()
    source["payload"] = raw
    operation = from_queue_record(source)
    assert not operation.projection_complete and operation.to_record() == source
    assert operation.to_payload() == raw


@pytest.mark.parametrize("payload", [{}, {"episode": {}, "movie": {}}, {"movie": None}])
def test_ambiguous_or_missing_progress_media_is_not_claimed_complete(payload):
    operation = from_queue_record(row("scrobble_stop", payload))
    assert not operation.projection_complete
    assert operation.context.kind is OperationKind.PROGRESS
    assert operation.to_payload() == payload


@pytest.mark.parametrize("payload", [{}, {"media": None}, {"media": {}}])
def test_missing_simkl_media_is_preserved_without_creating_an_identity(payload):
    operation = from_queue_record(row("simkl_sync_history", payload))
    assert not operation.projection_complete and operation.context.kind is OperationKind.HISTORY
    assert operation.to_payload() == payload


def test_queue_snapshot_has_no_mutable_alias_to_input_output_or_another_operation():
    original = row()
    operation = from_queue_record(original)
    other = from_queue_record(deepcopy(original))
    original["payload"]["movies"][0]["ids"]["imdb"] = "modified-input"
    returned = operation.to_record()
    returned["payload"]["movies"].clear()
    payload = operation.to_payload()
    payload["movies"][0]["watched_at"] = "modified-output"
    assert operation.to_record() == other.to_record()
    assert operation.context.payload.items[0].watched_at == STAMP
    assert operation.context.media[0].ids == (ProviderIdentifier("imdb", "tt1234567"),)


@pytest.mark.parametrize("operation_id,event_id", [("operation", "event"), (None, "event"), (None, None)])
def test_legacy_identity_is_stable_without_random_replacement_ids(operation_id, event_id):
    source = row(operation_id=operation_id, event_id=event_id)
    first, second = from_queue_record(source), from_queue_record(source)
    assert first.context == second.context
    assert first.context.identity.operation_id == (operation_id or event_id)
    assert first.context.identity.event_id == event_id
    assert first.to_record() == source


@pytest.mark.parametrize("stamp", [STAMP, "2024-02-03 04:05:06", "unknown-time", 12345, 12345.75])
def test_watch_time_representation_is_not_reinterpreted_as_queue_time(stamp):
    payload = {"movies": [{"ids": {"tmdb": 7}, "watched_at": stamp}]}
    operation = from_queue_record(row(payload=payload))
    assert operation.context.payload.items[0].watched_at == stamp
    assert operation.context.timing.occurred_at is None
    assert operation.to_payload() == payload


@pytest.mark.parametrize("event_type,field", [("sync_ratings", "rated_at"), ("sync_collection", "collected_at")])
def test_operation_specific_values_keep_exact_timestamps(event_type, field):
    payload = {"movies": [{"ids": {"tmdb": 0}, "rating": 0, field: STAMP}]}
    operation = from_queue_record(row(event_type, payload))
    item = operation.context.payload.items[0]
    assert getattr(item, field) == STAMP and item.media.ids == (ProviderIdentifier("tmdb", "0"),)
    if event_type == "sync_ratings":
        assert item.rating == 0


def test_activity_roundtrip_keeps_distinct_ids_legacy_fields_and_unknown_metadata():
    record = {
        "event_id": "event",
        "operation_id": "operation",
        "timestamp": "2020-01-01 01:02:03",
        "user": "casey",
        "server": "jellyfin",
        "event": "media.scrobble",
        "action": "mark_watched",
        "type": "episode",
        "title": "Display text only",
        "media_payload": {
            "media_type": "episode",
            "title": "Episode title",
            "season": 0,
            "episode": 0,
            "ids": {"TVDB": " 12 ", "opaque": {"future": True}, "boolean": True},
        },
        "progress": "100.0%",
        "raw_result": {"secret": "private-fixture"},
        "future_extension": [1, None],
    }
    operation = from_activity_record(record, namespace="activity-first")
    context = operation.context
    assert operation.to_record() == record and context.kind is OperationKind.OBSERVATION
    assert context.identity.operation_id == "operation" and context.identity.event_id == "event"
    assert context.source == EndpointReference("jellyfin", "casey") and not context.destinations
    assert context.media[0].ids == (ProviderIdentifier("tvdb", "12"),)
    assert (context.media[0].season, context.media[0].episode) == (0, 0)
    assert context.timing.recorded_at == record["timestamp"] and context.timing.occurred_at is None
    assert context.playback is None
    assert "private-fixture" not in repr(operation) and "casey" not in repr(operation)
    record["media_payload"]["ids"].clear()
    assert operation.context.media[0].ids == (ProviderIdentifier("tvdb", "12"),)


@pytest.mark.parametrize(
    "record",
    [
        {},
        {"type": "movie", "title": "Same title", "timestamp": 42},
        {"event_id": "event", "progress": False, "media_payload": None},
    ],
)
def test_old_activity_with_missing_metadata_stays_observation_only(record):
    operation = from_activity_record(record)
    context = operation.context
    assert operation.to_record() == record and context.kind is OperationKind.OBSERVATION
    assert not context.media[0].ids and context.timing.occurred_at is None
    assert context.playback is None and not context.destinations
    assert context.identity.operation_id == record.get("event_id")


def test_explicit_source_and_native_session_are_not_reconstructed_from_titles_or_players():
    source = EndpointReference("plex", "casey", "server-a")
    session = PlaybackSessionReference("native-session", source, "player", "device")
    parsed = media(rating_key="7", player="player", device="device")
    first = observation_from_media(
        parsed,
        operation_id="op",
        event_id="event",
        recorded_at="display-time",
        occurred_at=STAMP,
        source=source,
        playback=session,
        provenance=OperationProvenance(OperationOrigin.MANUAL, parsed.event),
        action="manual_scrobble",
    )
    assert first.media[0].native.scoped_key == ("plex", "server-a", "7")
    assert first.playback.scoped_key == ("plex", "server-a", "casey", "native-session")
    assert first.timing.occurred_at == STAMP and first.provenance.origin is OperationOrigin.MANUAL
    second = observation_from_media(parsed, operation_id="op2", event_id="event2", recorded_at="display-time")
    assert second.playback is None and second.media[0].native.scoped_key is None
    assert first.identity != second.identity
    assert first.media[0].ids == second.media[0].ids


def test_get_operation_reads_existing_owned_queue_without_migrating_or_mutating(tmp_path):
    queue = QueueManager(tmp_path / "queue.db", clock=lambda: 123)
    payload = {"movies": [{"ids": {"imdb": "tt1234567"}, "watched_at": STAMP}]}
    item_id = queue.enqueue("sync_history", payload, username="partner", event_id="original-event", status="failed")
    before = queue.get_item(item_id)
    with queue._get_connection() as connection:
        schema = connection.execute("PRAGMA user_version").fetchone()[0]
        columns = [r[1] for r in connection.execute("PRAGMA table_info(queued_events)")]
    operation = queue.get_operation(item_id, namespace="first")
    assert operation.to_record() == before and queue.get_item(item_id) == before
    assert operation.context.identity.operation_id == "original-event"
    assert operation.context.source == EndpointReference()
    assert operation.context.playback is None and operation.context.timing.occurred_at is None
    assert operation.context.destinations == (EndpointReference("trakt", "partner"),)
    assert queue.get_operation(item_id + 1) is None
    with queue._get_connection() as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == schema == 4
        assert [r[1] for r in connection.execute("PRAGMA table_info(queued_events)")] == columns


@pytest.mark.parametrize(
    "service,raw,account,instance,session",
    [
        (
            "jellyfin",
            {"ServerId": "server-a", "UserId": "account-a", "PlaySessionId": "session-a"},
            "account-a",
            "server-a",
            "session-a",
        ),
        ("emby", {"PlaySessionId": "session-a"}, None, None, "session-a"),
        (
            "plex",
            {"Account": {"id": 42}, "Server": {"uuid": "server-a"}, "Player": {"uuid": "player-a"}},
            "42",
            "server-a",
            None,
        ),
        ("standalone", {"UserId": "unsupported-input", "PlaySessionId": "unsupported-input"}, None, None, None),
    ],
)
def test_queue_preserves_only_explicit_source_provenance(tmp_path, service, raw, account, instance, session):
    queue = QueueManager(tmp_path / "queue.db", clock=lambda: 123)
    parsed = media().model_copy(update={"username": "viewer", "server_type": service, "raw_payload": raw})
    payload = {"movies": [{"ids": {"imdb": "tt1234567"}, "watched_at": STAMP}]}
    source_stamp = "2024-02-03T04:05:00-07:00"
    item_id = queue.enqueue(
        "sync_history",
        payload,
        username="recipient",
        eligibility_media=parsed,
        occurred_at=source_stamp,
    )
    operation = queue.get_operation(item_id)
    assert operation.to_payload() == payload
    assert operation.to_record() == queue.get_item(item_id) == queue.get_pending()[0]
    assert operation.context.source == EndpointReference(service, account, instance)
    assert operation.context.destinations == (EndpointReference("trakt", "recipient"),)
    assert operation.context.timing == OperationTiming(occurred_at=source_stamp, queued_at=123)
    assert operation.context.provenance.original_event == parsed.event
    assert operation.context.provenance.source_profile == "viewer"
    if session:
        playback = operation.context.playback
        assert playback.session_id == session
        assert playback.scoped_key == ((service, instance, account, session) if instance and account else None)
    elif service == "plex":
        playback = operation.context.playback
        assert playback is not None
        assert playback.session_id is None
        assert playback.player_id == "player-a"
        assert playback.scoped_key is None
    else:
        assert operation.context.playback is None


@pytest.mark.parametrize(
    "event_type",
    [
        "scrobble_start",
        "scrobble_pause",
        "scrobble_stop",
        "sync_history",
        "sync_ratings",
        "sync_collection",
        "sync_watchlist",
        "simkl_sync_history",
    ],
)
@pytest.mark.asyncio
async def test_queue_dispatch_compatibility_preserves_exact_request_account_event_and_schema(tmp_path, event_type):
    queue = QueueManager(tmp_path / "queue.db", clock=lambda: 123)
    payload = {
        "movies": [{"ids": {"tmdb": 7}, "watched_at": STAMP, "rating": 8, "provider_extension": {"keep": [0, False]}}]
    }
    if event_type.startswith("scrobble_"):
        payload = {"show": {"ids": {"tvdb": 4}}, "episode": {"season": 0, "number": 0}, "progress": 88.8}
    elif event_type == "simkl_sync_history":
        payload = {"media": media().model_dump(mode="json"), "watched_at": STAMP}
    saved = deepcopy(payload)
    item_id = queue.enqueue(event_type, payload, username="partner", event_id="original-event")
    methods = [
        "scrobble_start",
        "scrobble_pause",
        "scrobble_stop",
        "sync_history",
        "sync_ratings",
        "sync_collection",
        "sync_watchlist",
    ]
    client = Mock(**{name: AsyncMock(return_value={"status": "success"}) for name in methods})
    client.is_authenticated.return_value = True
    users = Mock()
    users.get_client.return_value = client
    simkl = Mock()
    simkl.is_enabled.return_value = simkl.is_authenticated.return_value = True
    simkl.sync_history = AsyncMock(return_value={"status": "success"})
    callback = Mock()
    result = await queue_module.process_queue(
        client,
        queue,
        user_mgr=users,
        simkl_client=simkl,
        on_result=callback,
        collection_enabled=True,
    )
    assert result == {"succeeded": 1, "failed": 0, "processed": 1}
    assert queue.get_item(item_id)["payload"] == payload == saved
    assert queue.get_item(item_id)["status"] == "completed"
    assert callback.call_args.args[:4] == ("original-event", event_type, item_id, "success")
    if event_type == "simkl_sync_history":
        simkl.sync_history.assert_awaited_once()
        assert simkl.sync_history.call_args.args[0].model_dump(mode="json") == payload["media"]
        assert simkl.sync_history.call_args.kwargs["watched_at"] == STAMP
        users.get_client.assert_not_called()
    else:
        users.get_client.assert_called_once_with("partner")
        getattr(client, event_type).assert_awaited_once_with(payload)


@pytest.mark.parametrize("kind", ["movie", "episode", "show"])
def test_runtime_activity_observation_preserves_legacy_record_contract(runtime, monkeypatch, kind):
    from app import runtime as implementation

    monkeypatch.setattr(implementation.secrets, "token_hex", lambda count: "fixed-event-id")
    monkeypatch.setattr(runtime, "now", lambda tz=None: datetime(2024, 2, 3, 4, 5, 6, tzinfo=tz))
    parsed = media(media_type=kind, title="Fixture title", show_title="Fixture show", season=0, episode=0)
    event_id = runtime.log_event(parsed, "mark_watched", {"status": "success"})
    entry = runtime.recent_events[0]
    assert event_id == entry["event_id"] == entry["operation_id"] == "fixed-event-id"
    assert entry["timestamp"] == "2024-02-03 04:05:06" and entry["user"] == "casey" and entry["server"] == "plex"
    assert set(entry) == {
        "event_id",
        "operation_id",
        "timestamp",
        "user",
        "server",
        "event",
        "action",
        "source_type",
        "title",
        "type",
        "show_title",
        "duration_ms",
        "view_offset_ms",
        "media_payload",
        "progress",
        "is_anime",
        "result_status",
        "tracker_delivery",
        "delivery_status",
        "tracker_delivery_details",
        "raw_result",
        "cowatch_status",
        "rule_evaluation",
        "review_status",
        "review_payload",
    }
    operation = runtime.activity_delivery_mgr.get_operation(event_id, namespace="owned-activity")
    assert operation.to_record() == entry
    assert operation.context.kind is OperationKind.OBSERVATION and operation.context.identity.operation_id == event_id
    assert runtime.activity_delivery_mgr.get_operation("missing") is None


@pytest.mark.parametrize("record_kind", ["activity", "queue"])
def test_explicit_conversion_metadata_enriches_only_the_context(record_kind):
    source = EndpointReference("emby", "casey", "server-instance")
    session = PlaybackSessionReference("session", source)
    original = row() if record_kind == "queue" else {"event_id": "event", "type": "movie", "timestamp": "recorded"}
    convert = from_queue_record if record_kind == "queue" else from_activity_record
    operation = convert(original, source=source, playback=session, occurred_at=STAMP)
    assert operation.context.source == source and operation.context.playback == session
    assert operation.context.timing.occurred_at == STAMP
    assert operation.to_record() == original


@pytest.mark.parametrize("kind", ["sync_history", "scrobble_stop"])
def test_unknown_or_malformed_values_are_preserved_without_guessing(kind):
    payload = (
        {"movies": [{"ids": {"tmdb": True}, "watched_at": False}]}
        if kind == "sync_history"
        else {"movie": {"ids": {"tmdb": 0}}, "progress": True}
    )
    operation = from_queue_record(row(kind, payload))
    assert operation.to_payload() == payload
    if kind == "sync_history":
        assert operation.context.payload.items[0].watched_at is None
        assert not operation.context.media[0].ids
    else:
        assert operation.context.payload.progress is None


def test_progress_movie_identity_and_missing_media_do_not_alias_episode_fields():
    payload = {"movie": {"title": "Same title", "ids": {"imdb": "tt1234567"}, "number": 3}, "progress": 1}
    movie = from_queue_record(row("scrobble_start", payload))
    assert movie.projection_complete and movie.context.media[0].episode is None
    assert movie.context.payload.progress == 1
    missing = OperationContext(OperationIdentity(), "start", ProgressChange(None, "start", None))
    assert not missing.media


def test_newer_queue_schema_guard_is_not_bypassed_by_operation_reads(tmp_path):
    queue = QueueManager(tmp_path / "queue.db")
    queue._future_schema_version = 999
    with pytest.raises(RuntimeError, match="newer schema"):
        queue.get_operation(1)


def test_dotnet_fractional_iso_timestamps_parse_for_start_webhooks():
    from app.services.operation_conversion import (
        normalize_iso_timestamp,
        saved_observation_context,
        source_facts_from_media,
    )

    assert normalize_iso_timestamp("2026-12-06T20:00:00.1234567Z") == "2026-12-06T20:00:00.123456+00:00"
    assert normalize_iso_timestamp("2026-12-06T20:00:00.5Z") == "2026-12-06T20:00:00.500000+00:00"

    media = ParsedMedia(
        event="media.play",
        username="viewer",
        media_type="movie",
        title="Fixture film",
        server_type="jellyfin",
        rating_key="item-1",
        raw_payload={
            "NotificationType": "PlaybackStart",
            "UtcTimestamp": "2026-12-06T20:00:00.1234567Z",
            "ServerId": "srv-1",
            "UserId": "usr-1",
            "PlaySessionId": "sess-1",
        },
    )
    context = saved_observation_context(media, source_facts_from_media(media))
    assert context.timing.occurred_at == "2026-12-06T20:00:00.123456+00:00"
