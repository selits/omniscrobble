"""Characterize normalized event workflows without constructing HTTP or runtime."""

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime
from unittest.mock import AsyncMock, Mock

import pytest
import pytest_asyncio

from app.composition import ProductionServices, build_services
from app.lifecycle import ApplicationLifecycle
from app.metrics import MetricsRegistry
from app.plex_parser import ParsedMedia
from app.services.media_events import MediaEventProcessor
from app.services.queue_manager import QUEUE_CLAIM_LEASE_SECONDS, QueueManager, process_queue
from tests.test_composition import owned_config


@dataclass
class EventHarness:
    processor: MediaEventProcessor
    owner: ApplicationLifecycle
    services: ProductionServices

    async def drain(self):
        while self.owner.pending_tasks:
            await asyncio.gather(*tuple(self.owner.pending_tasks))
            await asyncio.sleep(0)


@pytest_asyncio.fixture
async def events(tmp_path, monkeypatch):
    config = owned_config(tmp_path)
    config.SCROBBLE_MODE = "scrobble"
    config.SYNC_COLLECTION = True
    config.CO_WATCH_USER = ""
    config.NOTIFY_ON_COLLECTION = False
    services = build_services(config, clock=lambda: 1_700_000_000.0)
    owner = ApplicationLifecycle(config, services, logging.getLogger("event-test"))
    trakt = services.trackers.trakt
    monkeypatch.setattr(trakt, "is_authenticated", Mock(return_value=True))
    for name in [
        "scrobble_start",
        "scrobble_pause",
        "scrobble_stop",
        "sync_history",
        "sync_ratings",
        "sync_collection",
    ]:
        monkeypatch.setattr(trakt, name, AsyncMock(return_value={"status": "success"}))
    monkeypatch.setattr(services.notifications, "dispatch", AsyncMock())

    async def record_mirror(event_id, mirror_call):
        await mirror_call

    processor = MediaEventProcessor(
        config=config,
        settings_mgr=services.settings,
        playback_mgr=services.playback,
        queue_mgr=services.queue,
        user_mgr=services.users,
        trakt=trakt,
        multi_tracker=services.multi_tracker,
        automation_rules_mgr=services.automation_rules,
        cowatch_mgr=services.household,
        loop_prevention=services.loop_prevention,
        reverse_sync_mgr=services.reconciliation,
        notifier=services.notifications,
        metrics_registry=MetricsRegistry(),
        scrobble_stats={"ratings": 0, "collections": 0},
        logger=logging.getLogger("event-test"),
        now=lambda tz=None: datetime.fromtimestamp(1_700_000_000.0, tz=tz),
        log_event=Mock(return_value="event-identity"),
        record_watch_stat=Mock(),
        create_task=owner.create_task,
        execute_cowatch_sync_for_event=AsyncMock(),
        execute_multi_tracker_dispatch=AsyncMock(),
        record_mirror_delivery=AsyncMock(side_effect=record_mirror),
        update_event_tracker_delivery=Mock(),
        record_queue_delivery=Mock(),
        _tracker_delivery_from_result=Mock(return_value={"trakt": "success"}),
    )
    try:
        yield EventHarness(processor, owner, services)
    finally:
        await owner.aclose()


def media(event="media.play", **kwargs):
    values = dict(
        event=event,
        media_type="movie",
        title="Sample film",
        username="casey",
        ids={"imdb": "tt1234567"},
        duration_ms=1_000_000,
        progress=10.0,
        view_offset_ms=100_000,
    )
    values.update(kwargs)
    return ParsedMedia(**values)


@pytest.mark.parametrize("key", ["rating-key", "tt1234567"])
@pytest.mark.asyncio
async def test_echo_guard_precedes_policy_accounts_and_activity(events, monkeypatch, key):
    p = events.processor
    p.loop_prevention.ignore(key)
    allowed = Mock(side_effect=AssertionError("echo reached media policy"))
    monkeypatch.setattr(p.settings_mgr, "is_media_allowed", allowed)
    result = await p.process_media_event(media(rating_key="rating-key"))
    assert result == {"status": "ignored", "reason": "loop_prevention", "key": key}
    p.log_event.assert_not_called()
    p.trakt.is_authenticated.assert_not_called()
    assert not events.owner.pending_tasks


@pytest.mark.asyncio
async def test_media_filter_precedes_automation_and_withholds_excluded_activity(events, monkeypatch):
    p = events.processor
    monkeypatch.setattr(p.settings_mgr, "is_media_allowed", lambda parsed: (False, "filtered library"))
    evaluate = Mock(side_effect=AssertionError("filter reached automation"))
    monkeypatch.setattr(p.automation_rules_mgr, "evaluate", evaluate)
    result = await p.process_media_event(media())
    assert result == {"status": "ignored", "reason": "Observation excluded by policy."}
    p.log_event.assert_not_called()
    p.trakt.is_authenticated.assert_not_called()


@pytest.mark.parametrize("decision,expected", [("suppress", "ignored"), ("review", "pending_review")])
@pytest.mark.asyncio
async def test_policy_holds_events_before_auth_and_strips_review_only_fields(events, monkeypatch, decision, expected):
    p = events.processor
    evaluation = {"decision": decision, "reason": "held by policy", "matched_rule": {"id": "rule"}}
    monkeypatch.setattr(p.automation_rules_mgr, "evaluate", lambda event: evaluation)
    result = await p.process_media_event(media(raw_payload={"private": "payload"}, file_path="/private/library"))
    assert result["status"] == expected and result["event_id"] == "event-identity"
    review = p.log_event.call_args.kwargs["review_payload"]
    if decision == "review":
        assert not {"raw_payload", "file_path", "poster_url", "backdrop_url"} & review.keys()
        assert review["username"] == "casey"
    else:
        assert review is None
    p.trakt.is_authenticated.assert_not_called()
    assert not events.owner.pending_tasks


@pytest.mark.asyncio
async def test_approved_review_bypasses_ordered_automation_and_keeps_media_filter(events, monkeypatch):
    p = events.processor
    evaluate = Mock(side_effect=AssertionError("approved event evaluated again"))
    monkeypatch.setattr(p.automation_rules_mgr, "evaluate", evaluate)
    allowed = Mock(return_value=(True, "allowed"))
    monkeypatch.setattr(p.settings_mgr, "is_media_allowed", allowed)
    result = await p.process_media_event(media(), skip_automation_rules=True)
    await events.drain()
    assert result["action"] == "scrobble_start"
    allowed.assert_called_once()
    p.trakt.scrobble_start.assert_awaited_once()


@pytest.mark.parametrize("authenticated,queue_user", [(False, "default"), (True, "casey")])
@pytest.mark.asyncio
async def test_transient_rating_preserves_profile_fallback_and_activity_queue_identity(
    events, monkeypatch, authenticated, queue_user
):
    p = events.processor
    partner = p.user_mgr.get_client("casey")
    monkeypatch.setattr(partner, "is_authenticated", lambda: authenticated)
    monkeypatch.setattr(partner, "sync_ratings", AsyncMock(return_value={"status": 503, "error": "unavailable"}))
    p.trakt.sync_ratings.return_value = {"status": 503, "error": "unavailable"}
    result = await p.process_media_event(media("media.rate", rating=8))
    await events.drain()
    queued = p.queue_mgr.get_pending()
    assert result["result"]["queued"] is True
    assert len(queued) == 1 and queued[0]["username"] == queue_user
    assert queued[0]["event_id"] == "event-identity"
    assert queued[0]["event_type"] == "sync_ratings"
    assert p.scrobble_stats["ratings"] == 1
    if authenticated:
        p.trakt.sync_ratings.assert_not_awaited()
    else:
        p.trakt.sync_ratings.assert_awaited_once()


@pytest.mark.asyncio
async def test_unauthenticated_event_stops_before_playback_and_outbound_work(events, monkeypatch):
    p = events.processor
    monkeypatch.setattr(p.trakt, "is_authenticated", Mock(return_value=False))
    result = await p.process_media_event(media())
    assert result == {"status": "error", "message": "Trakt not authenticated"}
    p.trakt.scrobble_start.assert_not_awaited()
    p.log_event.assert_not_called()
    assert not events.owner.pending_tasks


@pytest.mark.parametrize(
    "event,progress,action",
    [
        ("media.play", 1, "scrobble_start"),
        ("media.pause", 50, "scrobble_pause"),
        ("media.pause", 95, "scrobble_stop"),
        ("media.stop", 50, "playback_stopped"),
        ("media.stop", 95, "scrobble_stop"),
        ("media.scrobble", 100, "mark_watched"),
        ("media.rate", 0, "rate"),
        ("library.new", 0, "collection"),
    ],
)
@pytest.mark.asyncio
async def test_live_trakt_writes_respect_pause_without_queueing(events, monkeypatch, event, progress, action):
    processor = events.processor
    processor.settings_mgr.set_tracker_enabled("trakt", False)
    monkeypatch.setattr(processor.trakt, "is_authenticated", Mock(return_value=False))
    item = media(event, progress=progress, rating=8 if event == "media.rate" else None)
    response = await processor.process_media_event(item)
    await events.drain()

    assert response["action"] == action
    result = response["result"]
    outcomes = [result["scrobble"]] if action == "mark_watched" else [result]
    assert all(row["status"] == "skipped" for row in outcomes)
    assert all(row["reason"] == "Tracker is paused in global settings." for row in outcomes)
    for method in (
        "scrobble_start",
        "scrobble_pause",
        "scrobble_stop",
        "sync_history",
        "sync_ratings",
        "sync_collection",
    ):
        getattr(processor.trakt, method).assert_not_awaited()
    assert processor.queue_mgr.get_pending_count() == 0
    if event != "library.new":
        processor.execute_multi_tracker_dispatch.assert_awaited_once()
    if event == "media.play":
        assert processor.playback_mgr.get_active_sessions()[0]["title"] == item.title


@pytest.mark.asyncio
async def test_premature_scrobble_is_deferred_and_keeps_playback_session(events):
    p = events.processor
    p.settings_mgr.update_rules_settings({"movie_scrobble_threshold": 90})
    await p.process_media_event(media("media.play", progress=80, view_offset_ms=82400000, duration_ms=103000000))
    result = await p.process_media_event(
        media("media.scrobble", progress=80, view_offset_ms=82400000, duration_ms=103000000)
    )
    assert result["status"] == "deferred"
    assert p.playback_mgr.get_active_sessions()
    p.trakt.sync_history.assert_not_awaited()
    assert p.record_watch_stat.call_count == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("routed", [False, True])
@pytest.mark.parametrize(
    "position,duration,progress", [(0, 1_000_000, 0), (800_000, 1_000_000, 80), (950_000, 1_187_500, 80)]
)
async def test_deferred_scrobble_replaces_older_progress_before_stop_without_position(
    events, routed, position, duration, progress
):
    processor = events.processor
    processor.settings_mgr.update_rules_settings({"movie_scrobble_threshold": 90})
    if routed:
        processor.multi_tracker.anime_resolver.resolve = AsyncMock(return_value=None)
        processor.automation_rules_mgr.evaluate = Mock(return_value={"decision": "route", "trackers": ["trakt"]})

    await processor.process_media_event(media(progress=95, view_offset_ms=950_000))
    await processor.process_media_event(media("media.pause", progress=0, view_offset_ms=None))
    deferred = await processor.process_media_event(
        media("media.scrobble", progress=progress, view_offset_ms=position, duration_ms=duration)
    )
    assert deferred["status"] == "deferred"
    session = processor.playback_mgr.get_active_sessions()[0]
    assert session["state"] == "paused"
    assert session["progress"] == progress

    stopped = await processor.process_media_event(
        media("media.stop", progress=0, view_offset_ms=None, duration_ms=None)
    )
    await events.drain()
    assert stopped["action"] == "playback_stopped"
    assert processor.playback_mgr.get_recently_finished()["progress"] == progress
    if position == 0:
        # The resume-only stop is safe at zero.
        processor.trakt.scrobble_stop.assert_awaited_once()
        call = processor.trakt.scrobble_stop.call_args
        assert processor.trakt._prepare_scrobble_payload(*call.args, **call.kwargs)["progress"] == 0
    else:
        # Trakt may treat an 80% stop as watched even with a 90% app threshold.
        processor.trakt.scrobble_stop.assert_not_awaited()
    processor.trakt.sync_history.assert_not_awaited()
    processor.record_watch_stat.assert_not_called()
    processor.execute_cowatch_sync_for_event.assert_not_awaited()
    assert processor.queue_mgr.get_pending_count() == 0


@pytest.mark.asyncio
async def test_missing_scrobble_offset_recovers_progress_from_matching_session(events):
    p = events.processor
    p.settings_mgr.update_rules_settings({"movie_scrobble_threshold": 90})
    await p.process_media_event(media("media.play", progress=95, view_offset_ms=950000, duration_ms=1000000))
    result = await p.process_media_event(media("media.scrobble", progress=0, view_offset_ms=None, duration_ms=1000000))
    assert result["action"] == "mark_watched"
    p.trakt.scrobble_stop.assert_awaited_once()
    assert p.trakt.scrobble_stop.call_args.args[0]["progress"] == 95
    p.trakt.sync_history.assert_not_awaited()


@pytest.mark.asyncio
async def test_routed_native_completion_has_no_follow_up_history_when_tracker_pauses(events, monkeypatch):
    processor = events.processor

    async def pause_after_stop(*args, **kwargs):
        processor.settings_mgr.set_tracker_enabled("trakt", False)
        return {"status": "success", "trackers": ["trakt"], "trakt": {"status": "success"}}

    monkeypatch.setattr(processor.multi_tracker, "dispatch_scrobble", pause_after_stop)
    processor.settings_mgr.update_rules_settings({"movie_scrobble_threshold": 50})
    result = await processor.execute_automation_route(
        media("media.scrobble", progress=95), {"decision": "route", "trackers": ["trakt"], "profiles": []}, "webhook"
    )
    await events.drain()
    processor.trakt.sync_history.assert_not_awaited()
    assert result["result"]["trakt"]["status"] == "success"
    assert processor.queue_mgr.get_pending_count() == 0


@pytest.mark.parametrize("requested,profile_trackers", [(["trakt"], []), ([], ["simkl", "anilist", "mal"])])
@pytest.mark.asyncio
async def test_automation_profile_route_keeps_explicit_selection_after_pause(events, requested, profile_trackers):
    processor = events.processor
    processor.settings_mgr.set_tracker_enabled("trakt", False)
    processor.settings_mgr.update_rules_settings({"movie_scrobble_threshold": 50})
    await processor.execute_automation_route(
        media("media.scrobble", progress=95),
        {"decision": "route", "trackers": requested, "profiles": ["partner"]},
        "webhook",
    )
    await events.drain()
    sent = processor.execute_cowatch_sync_for_event.await_args
    assert sent.args[2] == ["partner"] and sent.kwargs["selected_trackers"] == profile_trackers
    processor.trakt.sync_history.assert_not_awaited()


@pytest.mark.parametrize("endpoint", ["webhook", "api_scrobble"])
@pytest.mark.parametrize("code", [429, 503])
@pytest.mark.asyncio
async def test_completed_watch_retries_only_selected_operation_with_activity_identity(events, endpoint, code):
    p = events.processor
    p.settings_mgr.update_rules_settings({"movie_scrobble_threshold": 50})
    p.trakt.scrobble_stop.return_value = {"status": code, "error": f"HTTP {code}"}
    result = await p.process_media_event(media("media.scrobble", progress=95), endpoint_name=endpoint)
    await events.drain()

    assert result["result"]["queued"] == (code == 429)
    p.trakt.scrobble_stop.assert_awaited_once()
    assert p.trakt.scrobble_stop.call_args.args[0]["progress"] == 95
    p.trakt.sync_history.assert_not_awaited()
    item = p.queue_mgr.get_item(1)
    assert item["event_type"] == "scrobble_stop"
    assert item["status"] == ("pending" if code == 429 else "failed")
    assert item["event_id"] == "event-identity"
    assert p.queue_mgr.get_item(2) is None
    operation = p.queue_mgr.get_operation(1)
    assert operation.context.source.service == ("plex" if endpoint == "webhook" else "standalone")
    if code == 503:
        assert p.queue_mgr.retry_failed_item(1, "event-identity") == "confirmation_required"
    p.record_watch_stat.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("routed", [False, True])
@pytest.mark.parametrize("progress,event_type", [(75, "sync_history"), (95, "scrobble_stop")])
async def test_trakt_first_send_survives_interrupted_process(
    events, monkeypatch, tmp_path, routed, progress, event_type
):
    p = events.processor
    p.settings_mgr.update_rules_settings({"movie_scrobble_threshold": 70})
    parsed = media("media.scrobble", progress=progress, view_offset_ms=int(progress * 10_000))
    captured = []

    async def capture_reservation(payload, *, progress=None):
        (reservation,) = p.queue_mgr.list_inspectable_items("processing", limit=10, offset=0)
        assert p.queue_mgr.claim_pending() == []
        if progress is not None:
            payload = {**payload.to_trakt_scrobble_payload(), "progress": round(progress, 1)}
        assert reservation["payload"] == payload
        assert reservation["event_type"] == event_type
        assert reservation["username"] == "default"
        captured.append((reservation, p.queue_mgr.backup_snapshot()))
        return {"status": "success"}

    provider = AsyncMock(side_effect=capture_reservation)
    monkeypatch.setattr(p.trakt, event_type, provider)
    if routed:
        p.multi_tracker.anime_resolver.resolve = AsyncMock(return_value=None)
        await p.execute_automation_route(parsed, {"decision": "route", "trackers": ["trakt"]}, "webhook")
    else:
        await p.process_media_event(parsed)
    await events.drain()

    ((reservation, snapshot),) = captured
    provider.assert_awaited_once()
    assert p.queue_mgr.list_inspectable_items("all", limit=10, offset=0) == []

    recovered = QueueManager(
        db_path=tmp_path / "interrupted-trakt.db",
        clock=lambda: reservation["created_at"] + QUEUE_CLAIM_LEASE_SECONDS,
    )
    recovered.restore_snapshot(snapshot)
    options = {"settings_manager": p.settings_mgr, "eligibility_policy": p.multi_tracker.eligibility}
    assert (await process_queue(p.trakt, recovered, **options))["processed"] == 0
    item_id = reservation["id"]
    recovered_item = recovered.get_item(item_id)
    assert recovered_item["status"] == "failed"
    assert recovered_item["payload"] == reservation["payload"]
    assert recovered.retry_failed_item(item_id, None) == "confirmation_required"
    assert recovered.retry_failed_item(item_id, None, True) == "queued"
    provider.side_effect = None
    provider.return_value = {"status": "success"}
    assert (await process_queue(p.trakt, recovered, **options))["succeeded"] == 1
    assert provider.await_count == 2
    assert provider.await_args.args == (reservation["payload"],)


@pytest.mark.asyncio
async def test_outbound_exception_queues_completed_watch_and_retains_error_response(events):
    p = events.processor
    p.settings_mgr.update_rules_settings({"movie_scrobble_threshold": 50})
    p.trakt.scrobble_stop.side_effect = RuntimeError("upstream failed")
    result = await p.process_media_event(media("media.scrobble", progress=95))
    assert result == {"status": "error", "error": "upstream failed", "queued": False}
    assert p.queue_mgr.get_pending_count() == 0
    p.trakt.sync_history.assert_not_awaited()
    uncertain = p.queue_mgr.get_item(1)
    assert uncertain["event_type"] == "scrobble_stop" and uncertain["status"] == "failed"
    assert uncertain["event_id"] == "event-identity"
    assert p.queue_mgr.retry_failed_item(1, "event-identity") == "confirmation_required"
    p.record_queue_delivery.assert_called_once()
    assert p.record_queue_delivery.call_args.args[3] == "failed"
    assert p.queue_mgr.get_item(2) is None
    assert not events.owner.pending_tasks


@pytest.mark.asyncio
async def test_pause_over_threshold_records_once_and_later_stop_is_ignored(events):
    p = events.processor
    await p.process_media_event(media())
    paused = await p.process_media_event(media("media.pause", progress=95, view_offset_ms=950_000))
    stopped = await p.process_media_event(media("media.stop", progress=0, view_offset_ms=0))
    await events.drain()
    assert paused["action"] == "scrobble_stop"
    assert stopped == {
        "status": "ignored",
        "reason": "Watch already recorded for this playback session",
        "suppression_reason": "same_viewing_completion_already_claimed",
    }
    p.trakt.scrobble_stop.assert_awaited_once()
    p.record_watch_stat.assert_called_once()


@pytest.mark.asyncio
async def test_stop_below_threshold_still_closes_upstream_session_without_history(events):
    p = events.processor
    await p.process_media_event(media())
    result = await p.process_media_event(media("media.stop", progress=0, view_offset_ms=None))
    await events.drain()
    assert result["action"] == "playback_stopped"
    assert p.trakt.scrobble_stop.call_args.args[0]["progress"] == 10.0
    p.trakt.sync_history.assert_not_awaited()
    p.record_watch_stat.assert_not_called()
    p.execute_cowatch_sync_for_event.assert_not_awaited()


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.asyncio
async def test_collection_toggle_and_transient_queue_contract(events, enabled):
    p = events.processor
    p.config.SYNC_COLLECTION = enabled
    p.trakt.sync_collection.return_value = {"status": 503, "error": "unavailable"}
    result = await p.process_media_event(media("library.new"))
    if enabled:
        assert result["action"] == "collection" and result["result"]["queued"]
        assert p.queue_mgr.get_pending()[0]["event_id"] == "event-identity"
        assert p.scrobble_stats["collections"] == 1
    else:
        assert result == {"status": "ignored", "reason": "Collection sync is disabled (SYNC_COLLECTION=false)"}
        p.trakt.sync_collection.assert_not_awaited()
        p.log_event.assert_not_called()


@pytest.mark.asyncio
async def test_collection_limit_is_actionable_and_never_queued(events):
    p = events.processor
    p.config.NOTIFY_ON_COLLECTION = True
    p.trakt.sync_collection.return_value = {
        "status": 420,
        "code": "collection_limit_reached",
        "error": "collection_limit_reached",
    }
    p.notifier.send_failure_alert = AsyncMock(return_value=True)

    result = await p.process_media_event(media("library.new"))
    await events.drain()

    assert result["status"] == "failed"
    assert result["result"]["status"] == "failed"
    assert not result["result"].get("queued")
    assert p.queue_mgr.get_pending() == []
    assert p.notifier.send_failure_alert.await_args.args[1:3] == (
        "Trakt collection",
        "collection_limit_reached",
    )
    p.notifier.dispatch.assert_not_awaited()


@pytest.mark.parametrize("endpoint", ["webhook", "webhook_jellyfin", "webhook_emby", "api_scrobble"])
@pytest.mark.asyncio
async def test_mirroring_keeps_current_source_labels_and_owned_background_delivery(events, monkeypatch, endpoint):
    p = events.processor
    p.settings_mgr.update_rules_settings({"movie_scrobble_threshold": 50})
    monkeypatch.setattr(p.settings_mgr, "is_multi_server_mirroring_enabled", lambda: True)
    mirror = AsyncMock(return_value={"status": "success"})
    monkeypatch.setattr(p.reverse_sync_mgr, "mirror_watched_status", mirror)
    await p.process_media_event(media("media.scrobble", progress=95), endpoint_name=endpoint)
    await events.drain()
    assert mirror.call_args.kwargs["source_server"] == ("plex" if endpoint == "webhook" else endpoint)
    assert p.record_mirror_delivery.call_args.args[0] == "event-identity"
    p.execute_multi_tracker_dispatch.assert_awaited_once()


@pytest.mark.asyncio
async def test_explicit_automation_route_preserves_retries_and_activity_delivery(events, monkeypatch):
    p = events.processor
    evaluation = {"decision": "route", "trackers": ["trakt"], "profiles": [], "matched_rule": {"id": "route"}}
    monkeypatch.setattr(p.automation_rules_mgr, "evaluate", lambda event: evaluation)
    dispatch = AsyncMock(return_value={"status": "success", "trackers": ["trakt"], "trakt": {"status": 429}})
    monkeypatch.setattr(p.multi_tracker, "dispatch_scrobble", dispatch)
    result = await p.process_media_event(media("media.stop", progress=95))
    await events.drain()
    assert result["event_id"] == "event-identity" and result["result"]["queued"]
    assert p.queue_mgr.get_pending()[0]["event_id"] == "event-identity"
    assert dispatch.call_args.kwargs["selected_trackers"] == ["trakt"]
    assert p.update_event_tracker_delivery.call_args.args[1] == {"trakt": "queued"}
    p.execute_multi_tracker_dispatch.assert_not_awaited()


@pytest.mark.asyncio
async def test_paused_destination_cannot_be_reenabled_by_an_explicit_automation_route(events, monkeypatch):
    p = events.processor
    monkeypatch.setattr(p.settings_mgr, "is_tracker_enabled", lambda tracker: False)
    evaluation = {"decision": "route", "trackers": ["trakt"], "profiles": [], "matched_rule": {"id": "route"}}
    dispatch = AsyncMock()
    monkeypatch.setattr(p.multi_tracker, "dispatch_scrobble", dispatch)
    result = await p.execute_automation_route(media(), evaluation, "webhook")
    assert result["status"] == "skipped"
    assert result["result"]["skipped"] == {}
    dispatch.assert_not_awaited()
    assert not events.owner.pending_tasks


@pytest.mark.parametrize("event", ["media.scrobble", "media.pause", "media.stop"])
@pytest.mark.asyncio
async def test_uncertain_live_history_is_linked_but_never_automatically_replayed(events, event):
    p = events.processor
    p.trakt.scrobble_stop.return_value = {"status": 503, "error": "HTTP 503"}
    p.trakt.sync_history.return_value = {"status": 503, "error": "HTTP 503"}
    response = await p.process_media_event(media(event, progress=95))
    await events.drain()
    assert response["result"]["queued"] is False
    assert p.queue_mgr.get_pending_count() == 0
    before = p.trakt.scrobble_stop.await_count, p.trakt.sync_history.await_count
    replay = await process_queue(p.trakt, p.queue_mgr)
    assert replay == {"processed": 0, "succeeded": 0, "failed": 0}
    assert (p.trakt.scrobble_stop.await_count, p.trakt.sync_history.await_count) == before
    item = p.queue_mgr.get_item(1)
    assert item["status"] == "failed" and item["event_id"] == "event-identity"
    assert item["username"] == "default"
    assert "uncertain" in item["last_error"].lower()
    assert p.queue_mgr.retry_failed_item(1, "event-identity") == "confirmation_required"
    assert p.queue_mgr.get_item(2) is None
    p.record_queue_delivery.assert_called_once()


@pytest.mark.asyncio
async def test_history_exception_preserves_the_only_selected_operation(events):
    p = events.processor
    p.settings_mgr.update_rules_settings({"movie_scrobble_threshold": 50})
    p.trakt.sync_history.side_effect = ValueError("Invalid JSON response")
    response = await p.process_media_event(media("media.scrobble", progress=75))
    assert response == {"status": "error", "error": "Invalid JSON response", "queued": False}
    p.trakt.scrobble_stop.assert_not_awaited()
    item = p.queue_mgr.get_item(1)
    assert item["event_type"] == "sync_history" and item["status"] == "failed"
    assert item["payload"] == p.trakt.sync_history.call_args.args[0]
    assert item["payload"]["movies"][0]["watched_at"] == "2023-11-14T22:13:20+00:00"
    assert p.queue_mgr.get_item(2) is None
    assert p.queue_mgr.get_pending_count() == 0


@pytest.mark.asyncio
async def test_late_local_exception_does_not_replay_successful_completion(events):
    p = events.processor
    p.settings_mgr.update_rules_settings({"movie_scrobble_threshold": 50})
    p.record_watch_stat.side_effect = ValueError("local statistics failure")
    response = await p.process_media_event(media("media.scrobble", progress=95))
    assert response == {"status": "error", "error": "local statistics failure", "queued": False}
    assert p.queue_mgr.get_item(1) is None
    p.trakt.scrobble_stop.assert_awaited_once()
    p.trakt.sync_history.assert_not_awaited()


@pytest.mark.parametrize("code,expected_state", [(429, "queued"), (503, "failed")])
@pytest.mark.asyncio
async def test_route_history_retry_obeys_shared_safety_policy(events, monkeypatch, code, expected_state):
    p = events.processor
    p.settings_mgr.update_rules_settings({"movie_scrobble_threshold": 50})
    evaluation = {"decision": "route", "trackers": ["trakt"], "profiles": []}
    monkeypatch.setattr(
        p.multi_tracker,
        "dispatch_scrobble",
        AsyncMock(return_value={"status": "success", "trackers": ["trakt"], "trakt": {"status": code}}),
    )
    p._tracker_delivery_from_result.return_value = {"trakt": "failed"}
    p.trakt.sync_history.return_value = {"status": code}
    response = await p.execute_automation_route(media("media.scrobble", progress=95), evaluation, "webhook")
    await events.drain()
    assert response["result"]["queued"] == (code == 429)
    item = p.queue_mgr.get_item(1)
    assert item["event_id"] == "event-identity"
    assert item["event_type"] == "scrobble_stop"
    assert item["status"] == ("pending" if code == 429 else "failed")
    assert p.queue_mgr.get_item(2) is None
    p.trakt.sync_history.assert_not_awaited()
    assert p.update_event_tracker_delivery.call_args.args[1] == {"trakt": expected_state}
    assert p.record_queue_delivery.call_count == (0 if code == 429 else 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("progress", [0, 79.96, 80, 89.9])
async def test_live_stop_never_promotes_zero_or_native_boundary_progress(events, progress):
    processor = events.processor
    processor.settings_mgr.update_rules_settings({"movie_scrobble_threshold": 90})
    # The heartbeat clock can estimate 99% without a matching server position.
    await processor.process_media_event(media())
    manager = processor.playback_mgr
    manager.record_heartbeat(manager._get_key(media()), progress=99)

    result = await processor.process_media_event(
        media("media.stop", progress=progress, view_offset_ms=round(progress * 10_000))
    )
    await events.drain()

    assert result["action"] == "playback_stopped"
    processor.trakt.sync_history.assert_not_awaited()
    processor.execute_cowatch_sync_for_event.assert_not_awaited()
    if progress == 0:
        assert processor.trakt.scrobble_stop.call_args.args[0]["progress"] == 0
    else:
        processor.trakt.scrobble_stop.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("view_offset_ms", [None, 0], ids=["omitted", "explicit-zero"])
async def test_zero_progress_episode_replay_and_later_observed_completion(events, monkeypatch, view_offset_ms):
    processor = events.processor
    processor.settings_mgr.update_rules_settings({"episode_scrobble_threshold": 80})
    stop_rejection = {"status": 422, "error": '{"error":"progress_too_low"}'}
    processor.trakt.scrobble_stop.return_value = stop_rejection
    elapsed = 0
    monkeypatch.setattr(processor.playback_mgr, "_clock", lambda: 1_700_000_000.0 + elapsed)

    def episode(event, **updates):
        return media(
            event,
            media_type="episode",
            title="Fixture episode",
            show_title="Fixture series",
            season=1,
            episode=2,
            duration_ms=1_200_000,
            **updates,
        )

    # Relative timing from the incident diagnostics export. It logs actions,
    # so later starts are modeled as resumes. Replay both raw offset variants.
    for elapsed, event in (
        (0, "media.play"),
        (131, "media.pause"),
        (154, "media.resume"),
        (177, "media.pause"),
        (206, "media.resume"),
        (249, "media.pause"),
        (282, "media.resume"),
    ):
        await processor.process_media_event(episode(event, progress=0, view_offset_ms=view_offset_ms))

    elapsed = 1245
    deferred = await processor.process_media_event(episode("media.scrobble", progress=0, view_offset_ms=view_offset_ms))
    assert deferred["status"] == "deferred"
    assert deferred["progress"] == 0
    assert processor.playback_mgr.get_active_count() == 1

    elapsed = 1372
    stopped = await processor.process_media_event(episode("media.stop", progress=0, view_offset_ms=view_offset_ms))
    elapsed = 1373
    await processor.process_media_event(episode("media.pause", progress=0, view_offset_ms=view_offset_ms))
    await events.drain()
    assert stopped["action"] == "playback_stopped"
    assert stopped["result"] == stop_rejection
    assert processor.trakt.scrobble_start.await_count == 4
    assert processor.trakt.scrobble_pause.await_count == 4
    processor.trakt.scrobble_stop.assert_awaited_once()
    assert processor.trakt.scrobble_stop.call_args.args[0]["progress"] == 0
    processor.trakt.sync_history.assert_not_awaited()
    processor.execute_cowatch_sync_for_event.assert_not_awaited()
    assert processor.queue_mgr.get_pending_count() == 0

    await processor.process_media_event(episode("media.play", progress=80, view_offset_ms=960_000))
    recovered = await processor.process_media_event(episode("media.scrobble", progress=0, view_offset_ms=None))
    assert recovered["action"] == "mark_watched"
    processor.trakt.sync_history.assert_awaited_once()


@pytest.mark.asyncio
async def test_missing_completion_offset_does_not_reuse_a_stale_session(events, monkeypatch):
    processor = events.processor
    manager = processor.playback_mgr
    await processor.process_media_event(media(progress=95, view_offset_ms=950_000))
    monkeypatch.setattr(manager, "_clock", lambda: 1_700_000_000.0 + manager.stale_timeout_seconds + 1)

    result = await processor.process_media_event(media("media.scrobble", progress=0, view_offset_ms=None))

    assert result["status"] == "deferred"
    processor.trakt.sync_history.assert_not_awaited()
    processor.trakt.scrobble_stop.assert_not_awaited()


@pytest.mark.asyncio
async def test_terminal_stop_then_late_scrobble_is_one_completion_and_rewatch_is_allowed(events):
    processor = events.processor
    await processor.process_media_event(media())

    stopped = media("media.stop", progress=95, view_offset_ms=950_000)
    first = await processor.process_media_event(stopped)
    late_scrobble = await processor.process_media_event(stopped.model_copy(update={"event": "media.scrobble"}))

    assert first["action"] == "scrobble_stop"
    assert late_scrobble["status"] == "ignored"
    processor.trakt.scrobble_stop.assert_awaited_once()
    processor.trakt.sync_history.assert_not_awaited()

    await events.drain()
    rewatch = media(progress=0, view_offset_ms=0)
    await processor.process_media_event(rewatch)
    second = await processor.process_media_event(
        rewatch.model_copy(update={"event": "media.stop", "progress": 95, "view_offset_ms": 950_000})
    )
    assert second["action"] == "scrobble_stop"
    assert processor.trakt.scrobble_stop.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("routed", [False, True])
@pytest.mark.parametrize("resume_offset", [None, 950_000])
async def test_duration_only_duplicate_updates_stop_evidence(events, routed, resume_offset):
    processor = events.processor
    if routed:
        processor.multi_tracker.anime_resolver.resolve = AsyncMock(return_value=None)
        processor.automation_rules_mgr.evaluate = Mock(return_value={"decision": "route", "trackers": ["trakt"]})
    start = media(duration_ms=None, progress=0, view_offset_ms=950_000)
    await processor.process_media_event(start)
    resume = start.model_copy(
        update={"event": "media.resume", "duration_ms": 1_000_000, "view_offset_ms": resume_offset}
    )
    assert (await processor.process_media_event(resume))["status"] == "ignored"
    assert processor.playback_mgr.get_active_sessions()[0]["progress"] == 95
    processor.trakt.scrobble_start.assert_awaited_once()
    stopped = await processor.process_media_event(
        resume.model_copy(update={"event": "media.stop", "duration_ms": None, "view_offset_ms": None, "progress": 0})
    )
    assert stopped["action"] == "scrobble_stop"
    call = processor.trakt.scrobble_stop.call_args
    assert processor.trakt._prepare_scrobble_payload(*call.args, **call.kwargs)["progress"] == 95


@pytest.mark.asyncio
@pytest.mark.parametrize("routed", [False, True])
@pytest.mark.parametrize("has_other_destination", [False, True])
async def test_definite_trakt_rejection_is_recoverable_without_repeating_other_deliveries(
    events, routed, has_other_destination
):
    processor = events.processor
    processor.settings_mgr.update_rules_settings({"movie_scrobble_threshold": 90})
    processor.trakt.scrobble_stop.side_effect = [
        {"status": 401, "error": "Unauthorized"},
        {"action": "scrobble"},
    ]
    if has_other_destination:
        simkl = processor.multi_tracker.simkl_client
        simkl.is_enabled = Mock(return_value=True)
        simkl.is_authenticated = Mock(return_value=True)
        simkl.scrobble_start = AsyncMock(return_value={"status": 201})
        simkl.sync_history = AsyncMock(return_value={"status": 201})
    if routed:
        processor.multi_tracker.anime_resolver.resolve = AsyncMock(return_value=None)
        trackers = ["trakt", "simkl"] if has_other_destination else ["trakt"]
        processor.automation_rules_mgr.evaluate = Mock(return_value={"decision": "route", "trackers": trackers})

    await processor.process_media_event(media())
    completion = media("media.scrobble", progress=95, view_offset_ms=950_000)
    await processor.process_media_event(completion)
    await events.drain()
    followup = await processor.process_media_event(completion.model_copy(update={"event": "media.stop"}))
    await events.drain()
    # This harness mocks standard background dispatch, leaving its prepared Simkl write pending.
    assert processor.queue_mgr.get_pending_count() == int(has_other_destination and not routed)
    if has_other_destination:
        assert followup["status"] == "ignored"
        (item,) = processor.queue_mgr.list_inspectable_items("confirm_required", limit=10, offset=0)
        item_id = item["id"]
        assert item["event_type"] == "scrobble_stop" and item["status"] == "failed"
        processor.trakt.scrobble_stop.assert_awaited_once()
        if routed:
            simkl.sync_history.assert_awaited_once()
        else:
            dispatches = processor.execute_multi_tracker_dispatch.await_args_list
            assert [call.args[1] for call in dispatches] == ["scrobble_start", "mark_watched"]
            prepared = dispatches[1].kwargs["prepared_simkl"]
            assert processor.queue_mgr.get_item(prepared.item_id)["event_type"] == "simkl_sync_history"
        assert processor.queue_mgr.retry_failed_item(item_id, item["event_id"]) == "confirmation_required"
        assert processor.queue_mgr.retry_failed_item(item_id, item["event_id"], True) == "queued"
        # Still unauthorized on the first attempt. Preserve recovery after reconnecting.
        processor.trakt.scrobble_stop.side_effect = [
            {"status": 403, "error": "Forbidden"},
            {"action": "scrobble"},
        ]
        options = {
            "settings_manager": processor.settings_mgr,
            "eligibility_policy": processor.multi_tracker.eligibility,
        }
        assert (await process_queue(processor.trakt, processor.queue_mgr, **options))["failed"] == 1
        assert processor.queue_mgr.retry_failed_item(item_id, item["event_id"], True) == "queued"
        assert (await process_queue(processor.trakt, processor.queue_mgr, **options))["succeeded"] == 1
        assert processor.queue_mgr.get_item(item_id)["status"] == "completed"
        assert processor.trakt.scrobble_stop.await_count == 3
        if routed:
            simkl.sync_history.assert_awaited_once()
    else:
        assert followup["action"] == "scrobble_stop"
        assert processor.queue_mgr.get_item(1) is None
        assert processor.trakt.scrobble_stop.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("reported_offset", [None, 950_000])
async def test_repeated_pause_completes_when_runtime_arrives(events, reported_offset):
    processor = events.processor
    processor.settings_mgr.update_rules_settings({"movie_scrobble_threshold": 90})
    await processor.process_media_event(media(duration_ms=None, progress=0, view_offset_ms=0))
    pause = media("media.pause", duration_ms=None, progress=0, view_offset_ms=950_000)
    assert (await processor.process_media_event(pause))["action"] == "scrobble_pause"
    corrected = pause.model_copy(
        update={
            "duration_ms": 1_000_000,
            "progress": 95 if reported_offset is not None else 0,
            "view_offset_ms": reported_offset,
        }
    )
    assert (await processor.process_media_event(corrected))["action"] == "scrobble_stop"
    assert (await processor.process_media_event(corrected))["status"] == "ignored"
    processor.trakt.scrobble_pause.assert_awaited_once()
    processor.trakt.scrobble_stop.assert_awaited_once()
    assert processor.trakt.scrobble_stop.call_args.args[0]["progress"] == 95


@pytest.mark.asyncio
async def test_pause_without_new_evidence_does_not_complete_from_prior_progress(events):
    processor = events.processor
    processor.settings_mgr.update_rules_settings({"movie_scrobble_threshold": 90})
    await processor.process_media_event(media(progress=95, view_offset_ms=950_000))
    pause = media("media.pause", duration_ms=1_000_000, progress=0, view_offset_ms=None)
    assert (await processor.process_media_event(pause))["action"] == "scrobble_pause"
    processor.trakt.scrobble_stop.assert_not_awaited()
    processor.trakt.sync_history.assert_not_awaited()


@pytest.mark.asyncio
async def test_repeated_start_and_pause_transitions_do_not_repeat_tracker_calls(events):
    processor = events.processor
    start = media(progress=10, view_offset_ms=100_000)
    await processor.process_media_event(start)

    repeated_start = await processor.process_media_event(start.model_copy())
    pause = start.model_copy(update={"event": "media.pause"})
    await processor.process_media_event(pause)
    repeated_pause = await processor.process_media_event(pause.model_copy())
    resume = await processor.process_media_event(pause.model_copy(update={"event": "media.resume"}))

    assert repeated_start["status"] == "ignored"
    assert repeated_pause["status"] == "ignored"
    assert "Duplicate playback transition" in repeated_start["reason"]
    assert "Duplicate playback transition" in repeated_pause["reason"]
    assert resume["action"] == "scrobble_start"
    assert processor.trakt.scrobble_start.await_count == 2
    assert processor.trakt.scrobble_pause.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("routed", [False, True])
async def test_resume_uses_measured_position_for_tracker_start(events, monkeypatch, routed):
    processor = events.processor
    now = 1_700_000_000.0
    monkeypatch.setattr(processor.playback_mgr, "_clock", lambda: now)
    if routed:
        processor.multi_tracker.anime_resolver.resolve = AsyncMock(return_value=None)
        processor.automation_rules_mgr.evaluate = Mock(return_value={"decision": "route", "trackers": ["trakt"]})

    def last_trakt_start_progress():
        return processor.trakt._prepare_scrobble_payload(*processor.trakt.scrobble_start.call_args.args)["progress"]

    await processor.process_media_event(media())
    now += 60
    await processor.process_media_event(media("media.pause", progress=0, view_offset_ms=None))
    resume = media("media.resume", progress=0, view_offset_ms=None)
    await processor.process_media_event(resume)
    await events.drain()

    assert last_trakt_start_progress() == 10.0
    if not routed:
        assert processor.execute_multi_tracker_dispatch.call_args.args[3] == 10.0
    assert processor.playback_mgr.get_active_sessions()[0]["progress"] == 16.0

    await processor.process_media_event(resume.model_copy(update={"view_offset_ms": 0}))
    assert last_trakt_start_progress() == 0.0
    await processor.process_media_event(resume.model_copy(update={"player": "Other player"}))
    assert last_trakt_start_progress() == 0.0
    processor.trakt.sync_history.assert_not_awaited()
    processor.trakt.scrobble_stop.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("routed", [False, True])
async def test_completion_keeps_session_and_blocks_later_writes_while_dispatch_is_in_flight(events, routed):
    processor = events.processor
    processor.settings_mgr.update_rules_settings({"movie_scrobble_threshold": 90})
    dispatch_started = asyncio.Event()
    finish_dispatch = asyncio.Event()

    async def stop(*args, **kwargs):
        dispatch_started.set()
        await finish_dispatch.wait()
        return {"action": "scrobble", "id": 10}

    processor.trakt.scrobble_stop.side_effect = stop
    if routed:
        processor.multi_tracker.anime_resolver.resolve = AsyncMock(return_value=None)
        processor.automation_rules_mgr.evaluate = Mock(
            return_value={
                "decision": "route",
                "trackers": ["trakt"],
                "matched_rule": "fixture",
            }
        )

    start = media(progress=0, view_offset_ms=0)
    await processor.process_media_event(start)
    scrobble = media("media.scrobble", progress=95, view_offset_ms=950_000)
    first = asyncio.create_task(processor.process_media_event(scrobble))
    try:
        await asyncio.wait_for(dispatch_started.wait(), timeout=2)
        assert processor.playback_mgr.is_scrobbled(scrobble)
        assert processor.playback_mgr.get_active_count() == 1
        assert not processor.playback_mgr.get_heartbeat_candidates(interval_seconds=0)
        repeated_start = await asyncio.wait_for(processor.process_media_event(start), timeout=2)
        assert repeated_start["status"] == "ignored"
        for event in ("media.scrobble", "media.resume", "media.pause", "media.stop"):
            response = await asyncio.wait_for(
                processor.process_media_event(scrobble.model_copy(update={"event": event})), timeout=2
            )
            assert response["status"] == "ignored", event
        assert processor.playback_mgr.get_active_count() == 0
        assert (await asyncio.wait_for(processor.process_media_event(start), timeout=2))["status"] == "ignored"
        assert (await asyncio.wait_for(processor.process_media_event(scrobble), timeout=2))["status"] == "ignored"
    finally:
        finish_dispatch.set()
        await first
    await events.drain()
    assert processor.playback_mgr.get_active_count() == 0
    processor.trakt.scrobble_start.assert_awaited_once()
    processor.trakt.scrobble_stop.assert_awaited_once()
    processor.trakt.sync_history.assert_not_awaited()

    await processor.process_media_event(media(progress=0, view_offset_ms=0))
    assert (await processor.process_media_event(scrobble))["action"] == "mark_watched"
    assert processor.trakt.scrobble_stop.await_count == 2


@pytest.mark.asyncio
async def test_background_tracker_delivery_holds_completed_slot_after_stop(events):
    processor = events.processor
    dispatch_started = asyncio.Event()
    finish_dispatch = asyncio.Event()

    async def deliver(_parsed, action, *_args, **_kwargs):
        if action == "mark_watched":
            dispatch_started.set()
            await finish_dispatch.wait()

    processor.execute_multi_tracker_dispatch = AsyncMock(side_effect=deliver)
    start = media(progress=0, view_offset_ms=0)
    scrobble = media("media.scrobble", progress=95, view_offset_ms=950_000)
    await processor.process_media_event(start)
    await processor.process_media_event(scrobble)
    try:
        await asyncio.wait_for(dispatch_started.wait(), timeout=2)
        stop = scrobble.model_copy(update={"event": "media.stop"})
        assert (await processor.process_media_event(stop))["status"] == "ignored"
        assert processor.playback_mgr.get_active_count() == 0
        assert (await processor.process_media_event(start))["status"] == "ignored"
        assert (await processor.process_media_event(scrobble))["status"] == "ignored"
        processor.trakt.scrobble_stop.assert_awaited_once()
    finally:
        finish_dispatch.set()
        await events.drain()
    assert (await processor.process_media_event(start))["action"] == "scrobble_start"
    assert (await processor.process_media_event(scrobble))["action"] == "mark_watched"
    assert processor.trakt.scrobble_stop.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("routed", [False, True])
async def test_unmatched_trakt_history_allows_a_later_valid_completion(events, routed):
    processor = events.processor
    processor.settings_mgr.update_rules_settings({"movie_scrobble_threshold": 80})
    processor.trakt.sync_history.return_value = {
        "added": {"movies": 0},
        "not_found": {"movies": [{"ids": {"imdb": "tt1234567"}}]},
    }
    if routed:
        processor.multi_tracker.anime_resolver.resolve = AsyncMock(return_value=None)
        processor.automation_rules_mgr.evaluate = Mock(return_value={"decision": "route", "trackers": ["trakt"]})
    await processor.process_media_event(media())
    result = await processor.process_media_event(media("media.scrobble", progress=80, view_offset_ms=800_000))
    delivery = result["result"]["trakt" if routed else "history"]
    assert delivery["status"] == 422
    assert processor.queue_mgr.get_pending_count() == 0
    stopped = await processor.process_media_event(media("media.stop", progress=95, view_offset_ms=950_000))
    assert stopped["action"] == "scrobble_stop"
    processor.trakt.scrobble_stop.assert_awaited_once()


@pytest.mark.parametrize("progress,code", [(75, 429), (80, 503), (80.04, 429), (95, 429), (95, 409)])
@pytest.mark.asyncio
async def test_routed_completion_retries_the_exact_request_without_trying_the_other_operation(events, progress, code):
    processor = events.processor
    processor.settings_mgr.update_rules_settings({"movie_scrobble_threshold": 70})
    processor.multi_tracker.anime_resolver.resolve = AsyncMock(return_value=None)
    response = {"status": code, "error": f"HTTP {code}"} if code != 409 else {"status": 409}
    processor.trakt.scrobble_stop.return_value = response
    processor.trakt.sync_history.return_value = response
    parsed = media("media.scrobble", progress=progress, view_offset_ms=int(progress * 10_000))

    await processor.execute_automation_route(parsed, {"decision": "route", "trackers": ["trakt"]}, "webhook")
    await events.drain()

    item = processor.queue_mgr.get_item(1)
    if round(progress, 1) > 80:
        processor.trakt.sync_history.assert_not_awaited()
        processor.trakt.scrobble_stop.assert_awaited_once()
        assert processor.trakt.scrobble_stop.call_args.kwargs["progress"] == progress
        if code != 409:
            assert item["event_type"] == "scrobble_stop"
            assert item["payload"]["progress"] == progress
    else:
        processor.trakt.scrobble_stop.assert_not_awaited()
        processor.trakt.sync_history.assert_awaited_once()
        assert item["event_type"] == "sync_history"
        assert item["payload"] == processor.trakt.sync_history.call_args.args[0]
        assert item["payload"]["movies"][0]["watched_at"] == "2023-11-14T22:13:20+00:00"
    if code == 409:
        assert item is None
    else:
        assert item["status"] == ("pending" if code == 429 else "failed")
    assert processor.queue_mgr.get_item(2) is None


@pytest.mark.asyncio
async def test_direct_rate_unmatched_trakt_response_records_failure_without_queueing(events, monkeypatch):
    processor = events.processor
    recorded_ratings: list[str] = []
    monkeypatch.setattr(processor.metrics_registry, "record_rating", recorded_ratings.append)
    processor.trakt.sync_ratings.return_value = {
        "added": {"movies": 0},
        "not_found": {"movies": [{"ids": {"tmdb": 404}}]},
    }

    result = await processor.process_media_event(media("media.rate", rating=8))

    assert result["action"] == "rate"
    assert result["result"]["status"] == 422
    assert result["result"]["error"] == "Trakt did not match the rated item."
    assert not result["result"].get("queued")
    assert processor.queue_mgr.get_pending_count() == 0
    assert recorded_ratings == ["failed"]
