"""Manual intent, recovery and rating contracts without the production controller."""

from collections import deque
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import FastAPI

from app.routes.manual import ManualScrobbleHandlers
from app.services.activity_delivery import ActivityDeliveryManager
from app.services.manual_scrobble import ManualScrobbleRequest, ManualScrobbleWorkflow, RemoveHistoryRequest
from tests.test_media_events import events as events
from tests.test_media_events import media


@pytest.fixture
def manual(events, monkeypatch):
    p = events.processor
    records, entries = [], deque()
    delivery = ActivityDeliveryManager(
        events=entries,
        save_events=Mock(),
        queue=p.queue_mgr,
        log_manager=events.services.logs,
        notifier=p.notifier,
        task_factory=events.owner.create_task,
        clock=lambda: 1_700_000_000.0,
    )

    def log_event(item, action, result, cowatch_status=None):
        event_id = f"manual-{len(records) + 1}"
        records.append((item, action, result, cowatch_status))
        entries.appendleft(
            {
                "event_id": event_id,
                "user": item.username,
                "tracker_delivery": delivery._tracker_delivery_from_result(result, action),
                "cowatch_status": cowatch_status,
            }
        )
        return event_id

    monkeypatch.setattr(
        p.multi_tracker,
        "dispatch_scrobble",
        AsyncMock(return_value={"trackers": ["trakt"], "trakt": {"status": "success"}}),
    )
    monkeypatch.setattr(
        p.multi_tracker,
        "dispatch_manual_scrobble",
        AsyncMock(
            return_value={"status": "success", "synced_trackers": ["trakt"], "errors": {}, "retryable_trackers": []}
        ),
    )
    monkeypatch.setattr(p.multi_tracker, "dispatch_unscrobble", AsyncMock(return_value={"removed_trackers": ["trakt"]}))
    workflow = ManualScrobbleWorkflow(
        config=p.config,
        trakt=p.trakt,
        user_mgr=p.user_mgr,
        multi_tracker=p.multi_tracker,
        playback_mgr=p.playback_mgr,
        queue_mgr=p.queue_mgr,
        notifier=p.notifier,
        metrics_registry=p.metrics_registry,
        logger=p.logger,
        now=p.now,
        create_task=events.owner.create_task,
        log_event=log_event,
        record_watch_stat=Mock(),
        record_queue_delivery=delivery.record_queue_delivery,
        _aggregate_delivery_status=delivery._aggregate_delivery_status,
        _tracker_delivery_from_result=delivery._tracker_delivery_from_result,
    )
    return SimpleNamespace(workflow=workflow, records=records, entries=entries, events=events)


@pytest.mark.parametrize("action", [" START ", "watched", "unknown", None])
@pytest.mark.asyncio
async def test_manual_action_normalization_preserves_start_and_watched_fallback(manual, action):
    h = manual
    w = h.workflow
    response = await w.scrobble(ManualScrobbleRequest(action=action, title="Sample film", trackers=["trakt"]), "actor")
    await h.events.drain()
    item, logged_action, result, cowatch = h.records[0]
    start = action == " START "
    assert response["action"] == ("start" if start else "watched")
    assert item.username == "actor" and item.player == "Web Dashboard"
    assert item.progress == (1.0 if start else 100.0)
    assert logged_action == ("manual_start" if start else "manual_scrobble")
    assert cowatch is None
    dispatch = w.multi_tracker.dispatch_scrobble if start else w.multi_tracker.dispatch_manual_scrobble
    assert dispatch.call_args.kwargs["selected_trackers"] == ["trakt"]
    assert dispatch.call_args.kwargs["trakt_client"] is w.trakt
    if start:
        w.record_watch_stat.assert_not_called()
    else:
        assert dispatch.call_args.kwargs["watched_at"] == "2023-11-14T22:13:20+00:00"
        w.record_watch_stat.assert_called_once()
    assert w.notifier.dispatch.call_args.kwargs["trackers"] == ["trakt"]


@pytest.mark.parametrize("operation", ["start", "watched", "remove"])
@pytest.mark.asyncio
async def test_nested_media_and_explicit_field_precedence_remain_consistent(manual, operation):
    h = manual
    values = dict(
        media={
            "media_type": "episode",
            "title": "Nested episode",
            "show_title": "A series",
            "year": 2020,
            "season": 3,
            "episode": 4,
            "ids": {"tmdb": 42},
            "duration_ms": 2_000_000,
        },
        title="Explicit episode",
        year=2024,
        season=0,
        trackers=[],
    )
    if operation == "remove":
        await h.workflow.remove_history(RemoveHistoryRequest(**values), "actor")
    else:
        await h.workflow.scrobble(ManualScrobbleRequest(action=operation, **values), "actor")
    await h.events.drain()
    item = h.records[0][0]
    assert (item.media_type, item.title, item.show_title, item.year, item.season, item.episode) == (
        "episode",
        "Explicit episode",
        "A series",
        2024,
        0,
        4,
    )
    assert item.ids == {"tmdb": 42}
    assert item.duration_ms == (None if operation == "remove" else 2_000_000)
    dispatch = {
        "start": h.workflow.multi_tracker.dispatch_scrobble,
        "watched": h.workflow.multi_tracker.dispatch_manual_scrobble,
        "remove": h.workflow.multi_tracker.dispatch_unscrobble,
    }[operation]
    assert dispatch.call_args.kwargs["selected_trackers"] == []


@pytest.mark.parametrize(
    "failure,queue_status,response_status", [(429, "pending", "queued"), (503, "failed", "failed")]
)
@pytest.mark.asyncio
async def test_history_retry_preserves_payload_activity_and_duplicate_confirmation(
    manual, failure, queue_status, response_status
):
    h = manual
    w = h.workflow
    original = {
        "shows": [
            {
                "title": "A series",
                "ids": {"tmdb": 42},
                "year": 2024,
                "seasons": [{"number": 1, "episodes": [{"number": 2, "watched_at": "original-time"}]}],
            }
        ]
    }
    w.multi_tracker.dispatch_manual_scrobble.return_value = {
        "status": "error",
        "synced_trackers": [],
        "errors": {"trakt": f"HTTP {failure}", "simkl": f"HTTP {failure}"},
        "retryable_trackers": ["trakt", "simkl"],
        "tracker_error_codes": {"trakt": failure, "simkl": failure},
        "retry_payloads": {"trakt": original},
    }
    response = await w.scrobble(
        ManualScrobbleRequest(title="A series", media_type="episode", season=1, episode=2), "actor"
    )
    await h.events.drain()
    assert response["status"] == response_status and "retry_payloads" not in response["result"]
    rows = [w.queue_mgr.get_item(index) for index in (1, 2)]
    assert {row["event_type"] for row in rows} == {"sync_history", "simkl_sync_history"}
    assert all(row["status"] == queue_status and row["event_id"] == response["event_id"] for row in rows)
    trakt = next(row for row in rows if row["event_type"] == "sync_history")
    simkl = next(row for row in rows if row["event_type"] == "simkl_sync_history")
    assert trakt["payload"] == original
    assert simkl["payload"]["watched_at"] == "2023-11-14T22:13:20+00:00"
    assert simkl["payload"]["media"]["username"] == "actor"
    assert h.entries[0]["tracker_delivery"] == {"trakt": response_status, "simkl": response_status}
    details = h.entries[0]["tracker_delivery_details"].values()
    assert {detail["queue_item_id"] for detail in details if detail.get("queue_item_id")} == {1, 2}
    if failure == 503:
        assert w.queue_mgr.retry_failed_item(trakt["id"], response["event_id"]) == "confirmation_required"
        assert (
            w.queue_mgr.retry_failed_item(trakt["id"], response["event_id"], confirm_duplicate_history=True) == "queued"
        )


@pytest.mark.asyncio
async def test_partial_delivery_keeps_success_and_queues_only_retryable_destination(manual):
    h = manual
    w = h.workflow
    w.multi_tracker.dispatch_manual_scrobble.return_value = {
        "synced_trackers": ["trakt"],
        "errors": {"simkl": "HTTP 429", "mal": "unsupported"},
        "retryable_trackers": ["simkl"],
        "tracker_error_codes": {"simkl": 429},
    }
    response = await w.scrobble(ManualScrobbleRequest(title="Sample film"), "actor")
    await h.events.drain()
    assert response["status"] == "partial"
    queued = w.queue_mgr.get_pending()
    assert len(queued) == 1 and queued[0]["event_type"] == "simkl_sync_history"
    assert h.entries[0]["tracker_delivery"]["trakt"] == "success"
    assert w.notifier.dispatch.call_args.kwargs["trackers"] == ["trakt"]


@pytest.mark.parametrize("operation", ["start", "watched", "remove"])
@pytest.mark.parametrize("partner_state", ["connected", "disconnected", "failure", "paused"])
@pytest.mark.asyncio
async def test_optional_partner_targeting_preserves_primary_result(manual, monkeypatch, operation, partner_state):
    h = manual
    w = h.workflow
    w.config.CO_WATCH_USER = "partner"
    partner = w.user_mgr.get_client("partner")
    monkeypatch.setattr(partner, "is_authenticated", lambda: partner_state != "disconnected")
    dispatch = {
        "start": w.multi_tracker.dispatch_scrobble,
        "watched": w.multi_tracker.dispatch_manual_scrobble,
        "remove": w.multi_tracker.dispatch_unscrobble,
    }[operation]
    if partner_state == "failure":
        dispatch.side_effect = [dispatch.return_value, RuntimeError("partner failed")]
    elif partner_state == "paused":
        dispatch.side_effect = [dispatch.return_value, {"status": "skipped", "trackers": []}]
    if operation == "remove":
        response = await w.remove_history(
            RemoveHistoryRequest(title="Sample film", cowatch=True, trackers=["trakt"]), "actor"
        )
    else:
        response = await w.scrobble(
            ManualScrobbleRequest(action=operation, title="Sample film", cowatch=True, trackers=["trakt"]), "actor"
        )
    await h.events.drain()
    assert response["status"] == "success"
    key = "cowatch_removed" if operation == "remove" else "cowatch_synced"
    assert response[key] is (partner_state == "connected")
    assert dispatch.await_count == (1 if partner_state == "disconnected" else 2)
    if partner_state != "disconnected":
        assert dispatch.await_args_list[1].kwargs["trakt_client"] is partner
        assert dispatch.await_args_list[1].kwargs["media"].username == "partner"
        assert dispatch.await_args_list[1].kwargs["selected_trackers"] == ["trakt"]
    assert h.records[0][0].username == "actor"
    assert h.records[0][3] == ({"synced": True, "target": "partner"} if partner_state == "connected" else None)


@pytest.mark.parametrize("operation", ["start", "watched", "remove"])
@pytest.mark.parametrize("selection", [None, ["simkl", "trakt"], ["simkl"], []])
@pytest.mark.asyncio
async def test_manual_partner_pass_uses_only_the_resolved_trakt_destination(manual, monkeypatch, operation, selection):
    workflow = manual.workflow
    workflow.config.CO_WATCH_USER = "partner"
    partner = workflow.user_mgr.get_client("partner")
    monkeypatch.setattr(partner, "is_authenticated", lambda: True)
    dispatch = {
        "start": workflow.multi_tracker.dispatch_scrobble,
        "watched": workflow.multi_tracker.dispatch_manual_scrobble,
        "remove": workflow.multi_tracker.dispatch_unscrobble,
    }[operation]
    payload = {"title": "Fixture", "cowatch": True, "trackers": selection}
    if operation == "remove":
        response = await workflow.remove_history(RemoveHistoryRequest(**payload), "actor")
        status_key = "cowatch_removed"
    else:
        response = await workflow.scrobble(ManualScrobbleRequest(action=operation, **payload), "actor")
        status_key = "cowatch_synced"
    await manual.events.drain()
    has_partner_pass = selection is None or "trakt" in selection
    assert response[status_key] is has_partner_pass
    assert dispatch.await_count == (2 if has_partner_pass else 1)
    owner = dispatch.await_args_list[0].kwargs
    assert owner["selected_trackers"] == selection and owner["trakt_client"] is workflow.trakt
    if has_partner_pass:
        target = dispatch.await_args_list[1].kwargs
        assert target["selected_trackers"] == ["trakt"] and target["trakt_client"] is partner
        if operation == "watched":
            assert target["watched_at"] == owner["watched_at"]


@pytest.mark.asyncio
async def test_removal_does_not_enqueue_history_write_or_increment_watch_statistics(manual):
    h = manual
    response = await h.workflow.remove_history(RemoveHistoryRequest(title="Sample film"), "actor")
    assert response["status"] == "success" and response["result"]["removed_trackers"] == ["trakt"]
    assert h.records[0][0].event == "manual.unscrobble" and h.records[0][0].progress == 0
    assert h.workflow.queue_mgr.get_pending_count() == 0
    h.workflow.record_watch_stat.assert_not_called()
    h.workflow.notifier.dispatch.assert_not_awaited()


@pytest.mark.parametrize("operation", ["start", "watched", "remove"])
@pytest.mark.asyncio
async def test_primary_dispatch_exception_propagates_without_inventing_success_or_retry(manual, operation):
    h = manual
    w = h.workflow
    dispatch = {
        "start": w.multi_tracker.dispatch_scrobble,
        "watched": w.multi_tracker.dispatch_manual_scrobble,
        "remove": w.multi_tracker.dispatch_unscrobble,
    }[operation]
    original = RuntimeError("primary dispatch failed")
    dispatch.side_effect = original
    with pytest.raises(RuntimeError) as caught:
        if operation == "remove":
            await w.remove_history(RemoveHistoryRequest(title="Sample film"), "actor")
        else:
            await w.scrobble(ManualScrobbleRequest(action=operation, title="Sample film"), "actor")
    assert caught.value is original
    assert not h.records and w.queue_mgr.get_pending_count() == 0
    w.notifier.dispatch.assert_not_awaited()


@pytest.mark.parametrize("operation", ["scrobble", "remove"])
@pytest.mark.asyncio
async def test_http_denial_precedes_profile_resolution_and_domain_workflow(manual, operation):
    h = manual
    profile = AsyncMock(side_effect=AssertionError("denied request fetched profile"))
    auth = Mock(return_value=False)
    audit = Mock()
    handlers = ManualScrobbleHandlers(
        workflow=h.workflow,
        is_admin_request=auth,
        get_cached_trakt_profile=profile,
        record_audit=audit,
        get_dashboard_principal=Mock(),
    )
    app = FastAPI()
    handler = handlers.manual_scrobble if operation == "scrobble" else handlers.remove_history_endpoint
    app.post("/manual")(handler)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
        response = await client.post("/manual", json={"title": "Sample film"})
    assert response.status_code == 401 and response.json()["detail"] == "Unauthorized: Admin access required"
    auth.assert_called_once()
    profile.assert_not_awaited()
    audit.assert_not_called()
    assert not h.records


@pytest.mark.parametrize("operation", ["scrobble", "remove"])
@pytest.mark.asyncio
async def test_demo_shortcut_avoids_auth_profile_and_persistence(manual, operation):
    h = manual
    profile = AsyncMock(side_effect=AssertionError("demo fetched profile"))
    auth = Mock(side_effect=AssertionError("demo requested authorization"))
    audit = Mock()
    handlers = ManualScrobbleHandlers(
        workflow=h.workflow,
        is_admin_request=auth,
        get_cached_trakt_profile=profile,
        record_audit=audit,
        get_dashboard_principal=Mock(),
    )
    app = FastAPI()
    app.post("/manual")(handlers.manual_scrobble if operation == "scrobble" else handlers.remove_history_endpoint)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
        response = await client.post("/manual?demo=true", json={"title": "Sample film", "cowatch": True})
    assert response.status_code == 200 and response.json()["status"] == "success"
    key = "synced_trackers" if operation == "scrobble" else "removed_trackers"
    assert response.json()["result"][key] == ["trakt", "simkl"]
    audit.assert_not_called()
    assert not h.records and h.workflow.queue_mgr.get_pending_count() == 0


@pytest.mark.parametrize(
    "profile,actor", [(None, "admin"), ({}, "admin"), ({"username": "local-actor"}, "local-actor")]
)
@pytest.mark.asyncio
async def test_http_actor_resolution_and_field_validation_remain_compatible(manual, profile, actor):
    h = manual
    handlers = ManualScrobbleHandlers(
        workflow=h.workflow,
        is_admin_request=lambda request: True,
        get_cached_trakt_profile=AsyncMock(return_value=profile),
        record_audit=Mock(),
        get_dashboard_principal=Mock(),
    )
    app = FastAPI()
    app.post("/manual")(handlers.manual_scrobble)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
        invalid = await client.post("/manual", json={"year": "not-a-year"})
        assert invalid.status_code == 422
        response = await client.post("/manual", json={"title": "Sample film"})
    await h.events.drain()
    assert response.status_code == 200 and h.records[0][0].username == actor
    handlers.get_cached_trakt_profile.assert_awaited_once()
    handlers.record_audit.assert_not_called()


@pytest.mark.parametrize("failure", [429, 503])
@pytest.mark.asyncio
async def test_direct_rating_reuses_event_processor_and_safe_retry_rules(events, failure):
    p = events.processor
    p.trakt.sync_ratings.return_value = {"status": failure, "error": f"HTTP {failure}"}
    result = await p.process_media_event(media("media.rate", rating=7), endpoint_name="api_scrobble")
    await events.drain()
    assert result["action"] == "rate" and result["result"]["queued"]
    queued = p.queue_mgr.get_pending()
    assert len(queued) == 1 and queued[0]["event_type"] == "sync_ratings"
    assert queued[0]["status"] == "pending" and queued[0]["event_id"] == "event-identity"
    p.trakt.sync_history.assert_not_awaited()
    p.trakt.scrobble_start.assert_not_awaited()
    p.record_watch_stat.assert_not_called()
