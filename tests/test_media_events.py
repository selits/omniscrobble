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
from tests.test_composition import owned_config


@dataclass
class EventHarness:
    processor: MediaEventProcessor
    owner: ApplicationLifecycle
    services: ProductionServices

    async def drain(self):
        while self.owner.pending_tasks:
            await asyncio.gather(*tuple(self.owner.pending_tasks))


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
    outcomes = [result["scrobble"], result["history"]] if action == "mark_watched" else [result]
    assert all(row == {"status": "skipped", "reason": "Tracker is paused in global settings."} for row in outcomes)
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
async def test_missing_scrobble_offset_recovers_progress_from_matching_session(events):
    p = events.processor
    p.settings_mgr.update_rules_settings({"movie_scrobble_threshold": 90})
    await p.process_media_event(media("media.play", progress=95, view_offset_ms=950000, duration_ms=1000000))
    result = await p.process_media_event(
        media("media.scrobble", progress=0, view_offset_ms=None, duration_ms=1000000)
    )
    assert result["action"] == "mark_watched"
    p.trakt.sync_history.assert_awaited_once()


@pytest.mark.asyncio
async def test_routed_history_rechecks_pause_after_playback_call(events, monkeypatch):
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
    assert result["result"]["trakt_history"]["status"] == "skipped"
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
@pytest.mark.asyncio
async def test_completed_watch_retries_scrobble_and_history_with_one_activity_identity(events, endpoint):
    p = events.processor
    p.settings_mgr.update_rules_settings({"movie_scrobble_threshold": 50})
    p.trakt.scrobble_stop.return_value = {"status": 503, "error": "unavailable"}
    p.trakt.sync_history.return_value = {"status": 429, "error": "rate limited"}
    result = await p.process_media_event(media("media.scrobble", progress=95), endpoint_name=endpoint)
    await events.drain()
    queued = p.queue_mgr.get_pending()
    assert result["result"]["queued"] is True
    assert {row["event_type"] for row in queued} == {"sync_history"}
    uncertain = p.queue_mgr.get_item(1)
    assert uncertain["event_type"] == "scrobble_stop" and uncertain["status"] == "failed"
    assert uncertain["event_id"] == "event-identity"
    assert p.queue_mgr.retry_failed_item(1, "event-identity") == "confirmation_required"
    p.record_queue_delivery.assert_called_once()
    assert p.record_queue_delivery.call_args.args[3] == "failed"
    assert all(row["event_id"] == "event-identity" for row in queued)
    queued_history = p.queue_mgr.get_operation(queued[0]["id"])
    assert queued_history.context.source.service == ("plex" if endpoint == "webhook" else "standalone")
    assert queued_history.context.timing.occurred_at is None
    history = p.trakt.sync_history.call_args.args[0]
    assert history["movies"][0]["watched_at"] == "2023-11-14T22:13:20+00:00"
    p.record_watch_stat.assert_called_once()


@pytest.mark.asyncio
async def test_outbound_exception_queues_completed_watch_and_retains_error_response(events):
    p = events.processor
    p.settings_mgr.update_rules_settings({"movie_scrobble_threshold": 50})
    p.trakt.scrobble_stop.side_effect = RuntimeError("upstream failed")
    result = await p.process_media_event(media("media.scrobble", progress=95))
    assert result == {"status": "error", "error": "upstream failed", "queued": True}
    queued = p.queue_mgr.get_pending()
    assert {row["event_type"] for row in queued} == {"sync_history"}
    uncertain = p.queue_mgr.get_item(1)
    assert uncertain["event_type"] == "scrobble_stop" and uncertain["status"] == "failed"
    assert uncertain["event_id"] == "event-identity"
    assert p.queue_mgr.retry_failed_item(1, "event-identity") == "confirmation_required"
    p.record_queue_delivery.assert_called_once()
    assert p.record_queue_delivery.call_args.args[3] == "failed"
    assert all(row["event_id"] == "event-identity" for row in queued)
    assert not events.owner.pending_tasks


@pytest.mark.asyncio
async def test_pause_over_threshold_records_once_and_later_stop_is_ignored(events):
    p = events.processor
    await p.process_media_event(media())
    paused = await p.process_media_event(media("media.pause", progress=95, view_offset_ms=950_000))
    stopped = await p.process_media_event(media("media.stop", progress=0, view_offset_ms=0))
    await events.drain()
    assert paused["action"] == "scrobble_stop"
    assert stopped == {"status": "ignored", "reason": "Watch already recorded for this playback session"}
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
    assert result["result"]["skipped"]["trakt"]["status"] == "skipped"
    dispatch.assert_not_awaited()
    assert not events.owner.pending_tasks


@pytest.mark.parametrize("event", ["media.scrobble", "media.pause", "media.stop"])
@pytest.mark.asyncio
async def test_uncertain_live_history_is_linked_but_never_automatically_replayed(events, event):
    from app.services.queue_manager import process_queue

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
    for item_id in range(1, 3 if event == "media.scrobble" else 2):
        item = p.queue_mgr.get_item(item_id)
        assert item["status"] == "failed" and item["event_id"] == "event-identity"
        assert item["username"] == "default"
        assert "uncertain" in item["last_error"].lower()
        assert p.queue_mgr.retry_failed_item(item_id, "event-identity") == "confirmation_required"
    assert p.record_queue_delivery.call_count == (2 if event == "media.scrobble" else 1)


@pytest.mark.asyncio
async def test_history_exception_does_not_replay_successful_scrobble(events):
    p = events.processor
    p.settings_mgr.update_rules_settings({"movie_scrobble_threshold": 50})
    p.trakt.sync_history.side_effect = ValueError("Invalid JSON response")
    response = await p.process_media_event(media("media.scrobble", progress=95))
    assert response == {"status": "error", "error": "Invalid JSON response", "queued": False}
    p.trakt.scrobble_stop.assert_awaited_once()
    item = p.queue_mgr.get_item(1)
    assert item["event_type"] == "sync_history" and item["status"] == "failed"
    assert item["payload"] == p.trakt.sync_history.call_args.args[0]
    assert item["payload"]["movies"][0]["watched_at"] == "2023-11-14T22:13:20+00:00"
    assert p.queue_mgr.get_item(2) is None
    assert p.queue_mgr.get_pending_count() == 0


@pytest.mark.asyncio
async def test_late_local_exception_does_not_replay_either_successful_history_write(events):
    p = events.processor
    p.settings_mgr.update_rules_settings({"movie_scrobble_threshold": 50})
    p.record_watch_stat.side_effect = ValueError("local statistics failure")
    response = await p.process_media_event(media("media.scrobble", progress=95))
    assert response == {"status": "error", "error": "local statistics failure", "queued": False}
    assert p.queue_mgr.get_item(1) is None
    p.trakt.scrobble_stop.assert_awaited_once()
    p.trakt.sync_history.assert_awaited_once()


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
    for item_id in (1, 2):
        item = p.queue_mgr.get_item(item_id)
        assert item["event_id"] == "event-identity"
        assert item["status"] == ("pending" if code == 429 else "failed")
    assert p.update_event_tracker_delivery.call_args.args[1] == {"trakt": expected_state}
    assert p.record_queue_delivery.call_count == (0 if code == 429 else 2)
