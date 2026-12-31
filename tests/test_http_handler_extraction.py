"""HTTP family contracts over owned services, without production assembly."""

import asyncio
from collections import deque
from dataclasses import fields
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import FastAPI, HTTPException, Request

from app.routes import activity, automation, queue, settings, webhooks
from app.routes.ingestion import IngestionHandlers
from app.services.dashboard_auth_manager import DashboardPrincipal
from tests.test_media_events import events as events
from tests.test_media_events import media


@pytest.fixture
def handlers(events, tmp_path, monkeypatch):
    services, p = events.services, events.processor
    p.config.WEBHOOK_SECRET = "route-handler-fixture"
    principal = Mock(return_value=DashboardPrincipal("casey", "admin", "local_account"))
    admin = Mock(return_value=True)
    records = deque(
        [
            {
                "event_id": f"event-{user}",
                "operation_id": f"operation-{user}",
                "user": user,
                "timestamp": "2026-01-01 00:00:00",
                "event": "media.scrobble",
                "action": "scrobble",
                "title": f"{user} film",
                "type": "movie",
                "show_title": "Private show",
                "server": "plex",
                "tracker_delivery": {"trakt": "success", "unknown": "private"},
                "tracker_delivery_details": {"trakt": {"queue_item_id": 4}},
                "rule_evaluation": {"decision": "route", "profiles": ["other"], "trackers": ["trakt"]},
                "raw_payload": {"secret": "fixture"},
            }
            for user in ("casey", "jordan")
        ]
    )
    logs = Mock()
    logs.get_logs = AsyncMock(return_value={"source": "app_buffer", "lines": ["sanitized fixture"]})
    logs.get_archive_settings.return_value = {"max_bytes": 1024, "backup_count": 1}
    values = dict(
        config=p.config,
        recent_events=records,
        project_activity=services.incognito.visible_activity,
        scrobble_stats={"total": 2, "movies": 2, "collections": 0},
        settings_mgr=services.settings,
        settings_manager=services.settings,
        queue_mgr=services.queue,
        item_allowed=Mock(return_value=True),
        trakt=services.trackers.trakt,
        simkl=services.trackers.simkl,
        mal=services.trackers.mal,
        tmdb=services.trackers.tmdb,
        tracker_states=services.multi_tracker.tracker_states,
        user_mgr=services.users,
        playback_mgr=services.playback,
        cowatch_mgr=services.household,
        log_mgr=logs,
        demo_mgr=Mock(),
        reverse_sync_mgr=services.reconciliation,
        reverse_sync_config_updated=asyncio.Event(),
        backup_schedule_config_updated=asyncio.Event(),
        session_polling_config_updated=asyncio.Event(),
        arr_watchlist_config_updated=asyncio.Event(),
        cloud_sync_config_updated=asyncio.Event(),
        on_max_event_history_changed=lambda: None,
        arr_bridge=services.acquisition,
        notifier=services.notifications,
        digest_mgr=services.digest,
        automation_rules_mgr=services.automation_rules,
        webhook_debugger=services.webhook_debugger,
        metrics_registry=p.metrics_registry,
        logger=p.logger,
        EVENTS_FILE=tmp_path / "route-events.json",
        is_admin_request=admin,
        get_dashboard_principal=principal,
        mask_username=Mock(return_value="MASKED"),
        save_recent_events=Mock(),
        save_scrobble_stats=Mock(),
        process_queue=AsyncMock(return_value={"succeeded": 1, "failed": 0, "processed": 1}),
        eligibility_policy=services.multi_tracker.eligibility,
        collection_enabled=p.config.SYNC_COLLECTION,
        observation_policy=services.multi_tracker.eligibility,
        next_plex_receipt=services.playback.next_plex_receipt,
        record_queue_delivery=Mock(),
        invalidate_arr_acquisition_config_cache=Mock(),
        now=lambda tz=None: datetime.fromtimestamp(1_700_000_000, tz=tz),
        process_media_event=AsyncMock(return_value={"status": "success", "event_id": "approved-result"}),
        check_review_media=services.settings.is_media_allowed,
        verify_webhook_token=Mock(),
        get_effective_excluded_libraries=Mock(return_value=[]),
        is_temporary_error=p.is_temporary_error,
        create_task=events.owner.create_task,
        log_event=Mock(return_value="synthetic-event"),
        execute_cowatch_sync=AsyncMock(),
        on_events_cleared=Mock(),
        up_next_mgr=None,
        anilist_client=None,
        mal_client=None,
        tmdb_client=None,
        run_keep_safe_sync=None,
        on_arr_watch_list_event=None,
    )
    values["demo_mgr"].get_demo_events.return_value = [{"title": "demo film"}, {"title": "second demo"}]
    values["demo_mgr"].get_demo_webhook_debug_history.return_value = [{"id": "demo-entry"}]
    values["demo_mgr"].get_demo_logs.return_value = ["demo log"]
    values["demo_mgr"].get_demo_playback.return_value = {"title": "demo film"}
    for target, name, replacement in [
        (services.notifications, "send_test_notification", AsyncMock(return_value=(True, "delivered"))),
        (services.notifications, "send_operational_notification", AsyncMock(return_value=True)),
        (services.digest, "send_digest", AsyncMock(return_value={"status": "success"})),
    ]:
        monkeypatch.setattr(target, name, replacement)
    h = SimpleNamespace(values=values, events=events)
    for module, cls in [
        (activity, activity.ActivityHandlers),
        (queue, queue.QueueHandlers),
        (settings, settings.SettingsHandlers),
        (automation, automation.AutomationHandlers),
        (webhooks, webhooks.WebhookHandlers),
    ]:
        setattr(h, module.__name__.split(".")[-1], cls(**{f.name: values[f.name] for f in fields(cls)}))
    h.ingestion = IngestionHandlers(**{f.name: values[f.name] for f in fields(IngestionHandlers)})
    return h


def request(demo=False, payload=None):
    async def receive():
        import json

        return {"type": "http.request", "body": json.dumps(payload).encode(), "more_body": False}

    return Request(
        {"type": "http", "method": "POST", "path": "/", "query_string": b"demo=true" if demo else b"", "headers": []},
        receive=receive,
    )


@pytest.mark.parametrize("role", ["public", "member", "admin"])
def test_activity_visibility_and_pagination_keep_account_boundaries(handlers, role):
    h = handlers
    h.values["get_dashboard_principal"].return_value = (
        None if role == "public" else DashboardPrincipal("casey", role, "local_account")
    )
    result = h.activity.get_events(request(), limit=1)
    assert result["total"] == (1 if role == "member" else 2)
    row = result["events"][0]
    assert row["user"] == ("MASKED" if role == "public" else "casey")
    assert ("operation_id" in row) is (role != "public")
    assert ("raw_payload" in row) is (role == "admin")
    if role == "public":
        assert row["tracker_delivery"] == {"trakt": "success"} and row["show_title"] is None
    if role == "member":
        assert row["rule_evaluation"] == {"decision": "route"}
    assert len(result["events"]) == 1


@pytest.mark.parametrize("operation", ["clear_events", "reset_stats_endpoint"])
def test_activity_mutations_are_authorized_and_persist_only_after_access(handlers, operation):
    h = handlers
    h.values["is_admin_request"].return_value = False
    with pytest.raises(HTTPException) as exc:
        getattr(h.activity, operation)(request())
    assert exc.value.status_code == 401
    assert len(h.values["recent_events"]) == 2 and h.values["scrobble_stats"]["total"] == 2
    h.values["is_admin_request"].return_value = True
    getattr(h.activity, operation)(request())
    callback = "save_recent_events" if operation == "clear_events" else "save_scrobble_stats"
    h.values[callback].assert_called_once()


@pytest.mark.asyncio
async def test_demo_activity_playback_and_logs_bypass_private_services(handlers):
    h = handlers
    h.values["is_admin_request"].side_effect = AssertionError("demo reached authentication")
    assert h.activity.get_events(request(True), limit=1, offset=1) == {"events": [{"title": "second demo"}], "total": 2}
    h.activity.clear_events(request(True))
    h.activity.reset_stats_endpoint(request(True))
    assert h.activity.get_playback_status(request(True))["active_sessions"] == [{"title": "demo film"}]
    assert (await h.activity.get_system_logs(request(True)))["lines"] == ["demo log"]
    assert len(h.values["recent_events"]) == 2 and h.values["scrobble_stats"]["total"] == 2
    h.values["save_recent_events"].assert_not_called()
    h.values["get_dashboard_principal"].assert_not_called()
    h.values["log_mgr"].get_logs.assert_not_awaited()


@pytest.mark.asyncio
async def test_member_playback_and_owned_logs_keep_scope_and_admin_gate(handlers, monkeypatch):
    h = handlers
    h.values["get_dashboard_principal"].return_value = DashboardPrincipal("casey", "member", "local_account")
    h.values["is_admin_request"].return_value = False
    active, finished = Mock(return_value=[]), Mock(return_value=None)
    monkeypatch.setattr(h.activity.playback_mgr, "get_active_sessions", active)
    monkeypatch.setattr(h.activity.playback_mgr, "get_recently_finished", finished)
    h.activity.get_playback_status(request())
    active.assert_called_once_with(is_admin=False, profile_username="casey")
    finished.assert_called_once_with(is_admin=False, profile_username="casey")
    with pytest.raises(HTTPException) as exc:
        await h.activity.get_system_logs(request())
    assert exc.value.status_code == 401
    h.values["log_mgr"].get_logs.assert_not_awaited()
    h.values["is_admin_request"].return_value = True
    result = await h.activity.get_system_logs(request(), lines=17, source="buffer")
    assert result["archive_settings"] == {"max_bytes": 1024, "backup_count": 1}
    h.values["log_mgr"].get_logs.assert_awaited_once_with(lines=17, source="buffer")


@pytest.mark.parametrize(
    "status,code",
    [
        ("not_found", 404),
        ("not_failed", 409),
        ("confirmation_required", 409),
        ("unsupported", 400),
        ("not_retryable", 409),
    ],
)
@pytest.mark.asyncio
async def test_activity_retry_keeps_recovery_classification(handlers, monkeypatch, status, code):
    h = handlers
    retry = Mock(return_value=status)
    monkeypatch.setattr(h.queue.queue_mgr, "retry_failed_item", retry)
    item = {"event_id": "event-casey", "event_type": "sync_history"}
    get_item = Mock(return_value=item)
    monkeypatch.setattr(h.queue.queue_mgr, "get_item", get_item)
    with pytest.raises(HTTPException) as exc:
        await h.queue.retry_event_delivery("event-casey", request(payload={"queue_item_id": 4}))
    assert exc.value.status_code == code
    retry.assert_called_once_with(4, "event-casey", False)
    h.values["record_queue_delivery"].assert_not_called()


@pytest.mark.parametrize("payload", [{}, {"queue_item_id": "invalid"}, [], None])
@pytest.mark.asyncio
async def test_retry_malformed_body_is_rejected_without_queue_mutation(handlers, payload):
    with pytest.raises(HTTPException) as exc:
        await handlers.queue.retry_event_delivery("event-casey", request(payload=payload))
    assert exc.value.status_code == 400


@pytest.mark.asyncio
async def test_retry_links_original_event_and_requires_boolean_confirmation(handlers, monkeypatch):
    h = handlers
    retry = Mock(return_value="queued")
    monkeypatch.setattr(h.queue.queue_mgr, "retry_failed_item", retry)
    get_item = Mock(return_value={"event_id": "event-casey", "event_type": "simkl_history", "retry_count": 2})
    monkeypatch.setattr(h.queue.queue_mgr, "get_item", get_item)
    result = await h.queue.retry_event_delivery(
        "event-casey", request(payload={"queue_item_id": "4", "confirm_duplicate_history": True})
    )
    assert result == {"status": "queued", "event_id": "event-casey", "queue_item_id": 4}
    get_item.assert_any_call(4, include_eligibility=True, include_source_context=True)
    h.values["item_allowed"].assert_called_once()
    retry.assert_called_once_with(4, "event-casey", True)
    h.values["record_queue_delivery"].assert_called_once_with(
        "event-casey", "simkl_history", 4, "queued", "Manually queued for retry.", 4
    )


@pytest.mark.asyncio
async def test_queue_admin_gate_precedes_all_mutations_and_demo_drain_does_no_work(handlers):
    h = handlers
    h.values["is_admin_request"].return_value = False
    for operation in [h.queue.trigger_queue_retry, h.queue.retry_event_delivery]:
        with pytest.raises(HTTPException) as exc:
            if operation == h.queue.retry_event_delivery:
                await operation("event", request(payload={"queue_item_id": 1}))
            else:
                await operation(request())
        assert exc.value.status_code == 401
    for operation in [h.queue.trigger_queue_clear, h.queue.trigger_queue_prune]:
        with pytest.raises(HTTPException):
            operation(request())
    assert (await h.queue.trigger_queue_retry(request(True)))["pending_count"] == 0
    h.values["process_queue"].assert_not_awaited()
    h.values["is_admin_request"].return_value = True
    await h.queue.trigger_queue_retry(request())
    h.values["process_queue"].assert_awaited_once_with(
        h.queue.trakt,
        h.queue.queue_mgr,
        user_mgr=h.queue.user_mgr,
        on_result=h.queue.record_queue_delivery,
        simkl_client=h.queue.simkl,
        eligibility_policy=h.queue.eligibility_policy,
        settings_manager=h.queue.settings_manager,
        collection_enabled=h.queue.collection_enabled,
    )


@pytest.mark.parametrize("days", [None, 0, 12])
def test_queue_prune_preserves_optional_body_and_retention(handlers, monkeypatch, days):
    prune = Mock(return_value=3)
    monkeypatch.setattr(handlers.queue.queue_mgr, "prune_queue", prune)
    payload = None if days is None else queue.QueuePruneRequest(days=days)
    result = handlers.queue.trigger_queue_prune(request(), payload)
    expected = 90 if days is None else days
    assert result == {"status": "ok", "pruned": 3, "retention_days": expected}
    prune.assert_called_once_with(days=expected)


def test_settings_public_projection_and_admin_profile_metadata(handlers):
    h = handlers
    h.values["config"].PLEX_ALLOWED_USERS = ["casey"]
    h.values["is_admin_request"].return_value = False
    public = h.settings.get_settings_endpoint(request())
    assert set(public["settings"]) == {"servers", "trackers", "multi_server_mirroring"}
    assert "credentials" not in public and "notification_profiles" not in public
    h.values["is_admin_request"].return_value = True
    assert h.settings.get_settings_endpoint(request())["notification_profiles"] == ["casey"]


@pytest.mark.parametrize("mode", ["denied", "demo"])
def test_settings_shortcuts_do_not_reconfigure_or_persist(handlers, monkeypatch, mode):
    h = handlers
    update = Mock(side_effect=AssertionError("unexpected persistence"))
    monkeypatch.setattr(h.settings.settings_mgr, "update_all_settings", update)
    h.values["is_admin_request"].return_value = False
    payload = settings.SettingsUpdateRequest(servers={"plex": True})
    if mode == "demo":
        assert h.settings.save_all_settings_alias(payload, request(True))["status"] == "success"
    else:
        with pytest.raises(HTTPException) as exc:
            h.settings.update_settings_endpoint(payload, request())
        assert exc.value.status_code == 401
    update.assert_not_called()
    assert not h.settings.reverse_sync_config_updated.is_set()
    h.values["invalidate_arr_acquisition_config_cache"].assert_not_called()


def test_settings_write_reconfigures_owned_credentials_and_signals_workers(handlers, monkeypatch):
    h = handlers
    updates = []
    for client in [h.settings.trakt, h.settings.user_mgr, h.settings.simkl, h.settings.mal]:
        update = Mock()
        monkeypatch.setattr(client, "update_credentials", update)
        updates.append(update)
    recon, arr = Mock(), Mock()
    monkeypatch.setattr(h.settings.reverse_sync_mgr, "update_config", recon)
    monkeypatch.setattr(h.settings.arr_bridge, "update_config", arr)
    payload = settings.SettingsUpdateRequest(
        credentials={
            name: {"client_id": f"{name}-fixture", "client_secret": "secret-fixture"}
            for name in ["trakt", "simkl", "mal"]
        },
        reconciliation={"plex_url": "https://server.invalid", "plex_token": "server-fixture"},
        arr={"sonarr_url": "https://sonarr.invalid", "sonarr_api_key": "sonarr-fixture"},
        logs={"max_bytes": 1024 * 1024, "backup_count": 1},
    )
    assert h.settings.update_settings_endpoint(payload, request())["status"] == "success"
    for update in updates:
        update.assert_called_once()
        assert update.call_args.kwargs["client_secret"] == "secret-fixture"
    assert h.settings.reverse_sync_config_updated.is_set()
    assert recon.call_args.kwargs["plex_token"] == "server-fixture"
    assert arr.call_args.kwargs["sonarr_api_key"] == "sonarr-fixture"
    h.values["invalidate_arr_acquisition_config_cache"].assert_called_once()
    h.values["log_mgr"].reconfigure_archive.assert_called_once()


@pytest.mark.parametrize("category", ["servers", "server", "trackers", "tracker"])
def test_setting_toggle_normalization_uses_existing_manager(handlers, category):
    key = "plex" if category.startswith("server") else "trakt"
    result = handlers.settings.toggle_setting_endpoint(
        settings.SettingsToggleRequest(category=f" {category.upper()} ", key=f" {key.upper()} ", enabled=False),
        request(),
    )
    assert result["key"] == key and result["category"] == category and result["enabled"] is False


@pytest.mark.asyncio
async def test_notification_gate_and_error_shape_remain_compatible(handlers):
    h = handlers
    payload = settings.NotificationTestRequest(channel="discord")
    h.values["is_admin_request"].return_value = False
    with pytest.raises(HTTPException):
        await h.settings.test_notification_endpoint(payload, request())
    h.settings.notifier.send_test_notification.assert_not_awaited()
    assert (await h.settings.test_notification_endpoint(payload, request(True)))["success"] is True
    h.values["is_admin_request"].return_value = True
    h.settings.notifier.send_test_notification.return_value = (False, "not configured")
    result = await h.settings.test_notification_endpoint(payload, request())
    assert result.status_code == 400 and b'"success":false' in result.body


@pytest.mark.asyncio
async def test_notification_route_validation_and_digest_demo_are_preserved(handlers):
    h = handlers
    with pytest.raises(HTTPException) as exc:
        await h.settings.preview_notification_route_endpoint(
            settings.NotificationRoutePreviewRequest(event="invalid"), request()
        )
    assert exc.value.status_code == 400
    h.settings.notifier.send_operational_notification.assert_not_awaited()
    await h.settings.trigger_weekly_digest_endpoint(request(True))
    h.settings.digest_mgr.send_digest.assert_awaited_once_with(demo=True)


@pytest.mark.parametrize("decision", ["approve", "reject"])
@pytest.mark.asyncio
async def test_automation_review_keeps_claim_and_original_event_linkage(handlers, decision):
    h = handlers
    event = h.values["recent_events"][0]
    event.update(review_status="pending", review_payload=media().model_dump(mode="json"))
    result = await h.automation.decide_automation_review(
        event["event_id"], automation.AutomationReviewDecision(decision=decision), request()
    )
    assert result["status"] == ("approved" if decision == "approve" else "rejected")
    assert event["reviewed_at"] == "2023-11-14T22:13:20+00:00"
    if decision == "approve":
        assert event["approved_event_id"] == "approved-result"
        assert h.values["save_recent_events"].call_count == 2
        assert h.values["process_media_event"].call_args.kwargs["skip_automation_rules"] is True
    else:
        h.values["process_media_event"].assert_not_awaited()
    with pytest.raises(HTTPException) as exc:
        await h.automation.decide_automation_review(
            event["event_id"], automation.AutomationReviewDecision(decision=decision), request()
        )
    assert exc.value.status_code == 404


@pytest.mark.parametrize("failure", [RuntimeError, asyncio.CancelledError])
@pytest.mark.asyncio
async def test_automation_approval_failure_releases_claim_and_propagates(handlers, failure):
    h = handlers
    event = h.values["recent_events"][0]
    event.update(review_status="pending", review_payload=media().model_dump(mode="json"))
    h.values["process_media_event"].side_effect = failure("dispatch interrupted")
    with pytest.raises(failure):
        await h.automation.decide_automation_review(
            event["event_id"], automation.AutomationReviewDecision(decision="approve"), request()
        )
    assert event["review_status"] == "pending"
    assert h.values["save_recent_events"].call_count == 2


@pytest.mark.parametrize(
    "method,payload",
    [
        ("get_automation_rules", None),
        ("replace_automation_rules", []),
        ("evaluate_automation_rules", automation.AutomationEvaluationRequest(event={})),
        ("preview_automation_rules", automation.AutomationRulesPreviewRequest(rules=[], event={})),
        ("list_automation_review_events", None),
        ("decide_automation_review", automation.AutomationReviewDecision(decision="approve")),
    ],
)
@pytest.mark.asyncio
async def test_automation_admin_gate_is_unconditional_even_in_demo(handlers, method, payload):
    h = handlers
    h.values["is_admin_request"].return_value = False
    with pytest.raises(HTTPException) as exc:
        if method == "decide_automation_review":
            await getattr(h.automation, method)("event", payload, request(True))
        elif payload is None:
            getattr(h.automation, method)(request(True))
        else:
            getattr(h.automation, method)(payload, request(True))
    assert exc.value.status_code == 401
    h.values["process_media_event"].assert_not_awaited()


@pytest.mark.parametrize("source", ["standalone", "player", "plex", "jellyfin", "emby", "sonarr", "radarr"])
@pytest.mark.asyncio
async def test_webhook_demo_dry_run_never_dispatches_and_real_dispatch_keeps_gate(handlers, monkeypatch, source):
    h = handlers
    h.values["is_admin_request"].return_value = False
    import app.routes.webhooks as module

    for name in ["parse_plex_webhook", "parse_jellyfin_webhook", "parse_emby_webhook"]:
        monkeypatch.setattr(module, name, Mock(return_value=media()))
    for name in ["parse_sonarr_webhook", "parse_radarr_webhook"]:
        monkeypatch.setattr(module, name, Mock(return_value=("download", {}, media())))
    fixture_source = "standalone" if source == "player" else source
    h.webhooks.demo_mgr.get_demo_webhook_debug_history.return_value = [
        {"source": fixture_source, "payload": {"title": "Demo fixture", "media_type": "movie", "action": "scrobble"}}
    ]
    body = webhooks.ReplayWebhookRequest(source=source, payload={"title": "Fixture film"})
    assert (await h.webhooks.replay_debug_webhook(request(True), body))["status"] == "simulated"
    body.dispatch = True
    with pytest.raises(HTTPException) as exc:
        await h.webhooks.replay_debug_webhook(request(True), body)
    assert exc.value.status_code == 403
    h.values["process_media_event"].assert_not_awaited()
    h.values["is_admin_request"].return_value = True
    assert (await h.webhooks.replay_debug_webhook(request(), body))["status"] == "dispatched"
    assert h.values["process_media_event"].call_args.kwargs["endpoint_name"] == f"debug_replay_{source}"


@pytest.mark.asyncio
async def test_debug_history_and_clear_keep_distinct_auth_and_demo_rules(handlers):
    h = handlers
    h.values["is_admin_request"].return_value = False
    assert (await h.webhooks.get_debug_webhooks(request(True)))["webhooks"] == [{"id": "demo-entry"}]
    for call in [h.webhooks.get_debug_webhooks, h.webhooks.clear_debug_webhooks]:
        with pytest.raises(HTTPException) as exc:
            await call(request())
        assert exc.value.status_code == 403


@pytest.mark.parametrize("execute,paused", [(False, False), (True, False), (True, True)])
@pytest.mark.asyncio
async def test_synthetic_test_requires_admin_and_only_eligible_explicit_execution_writes(handlers, execute, paused):
    h = handlers
    payload = webhooks.TestWebhookRequest(title="Fixture film", media_type="movie", execute_trakt=execute)
    h.values["is_admin_request"].return_value = False
    with pytest.raises(HTTPException) as exc:
        await h.webhooks.trigger_test_webhook(payload, request(True))
    assert exc.value.status_code == 401
    h.values["is_admin_request"].return_value = True
    h.webhooks.settings_mgr.set_tracker_enabled("trakt", not paused)
    result = await h.webhooks.trigger_test_webhook(payload, request())
    assert result["status"] == "success"
    assert h.webhooks.trakt.sync_history.await_count == int(execute and not paused)
    if paused:
        assert result["result"]["status"] == "skipped"
        h.values["execute_cowatch_sync"].assert_not_awaited()
    h.values["log_event"].assert_called_once()


@pytest.mark.parametrize("module", [activity, queue, settings, automation, webhooks])
def test_focused_router_requires_all_bindings(module):
    with pytest.raises(ValueError, match="Missing .* route handlers"):
        module.create_router({})


@pytest.mark.asyncio
async def test_focused_routers_serve_typed_models_without_production_runtime(handlers):
    h = handlers
    app = FastAPI()
    for module in [activity, queue, settings, automation, webhooks]:
        family = getattr(h, module.__name__.split(".")[-1])
        bindings = {name: getattr(family, name, None) or getattr(h.ingestion, name) for _, name, _ in module._ROUTES}
        app.include_router(module.create_router(bindings))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
        assert (await client.get("/api/events?limit=1")).json()["total"] == 2
        assert (await client.post("/api/queue/prune")).json()["retention_days"] == 90
        assert (await client.post("/api/queue/prune", json={"days": "bad"})).status_code == 422
        assert (
            await client.post("/api/settings/toggle", json={"category": "invalid", "key": "plex", "enabled": True})
        ).status_code == 400
        assert (await client.get("/webhook")).json()["status"] == "online"


@pytest.mark.parametrize("source", ["sonarr", "radarr"])
@pytest.mark.parametrize("outcome", ["test", "disabled", "retry", "exception"])
@pytest.mark.asyncio
async def test_collection_webhooks_keep_source_specific_queue_stats_and_tasks(handlers, monkeypatch, source, outcome):
    h = handlers
    parsed = (
        media(media_type="episode", show_title="Fixture show", season=1, episode=2)
        if source == "sonarr"
        else media(year=2025)
    )
    payload = {"shows": [{"ids": {"tvdb": 1}}]} if source == "sonarr" else {"movies": [{"ids": {"imdb": "tt1234567"}}]}
    parser = Mock(return_value=("test" if outcome == "test" else "download", payload, parsed))
    monkeypatch.setattr(webhooks, f"parse_{source}_webhook", parser)
    h.webhooks.config.SYNC_COLLECTION = outcome != "disabled"
    h.webhooks.config.NOTIFY_ON_COLLECTION = True
    enqueue = Mock(return_value=7)
    monkeypatch.setattr(h.webhooks.queue_mgr, "enqueue", enqueue)
    h.webhooks.is_temporary_error = Mock(return_value=outcome == "retry")
    if outcome == "exception":
        h.webhooks.trakt.sync_collection.side_effect = RuntimeError("upstream fixture failure")
    result = await getattr(h.webhooks, f"{source}_webhook")(request(payload={"eventType": "Download"}))
    h.webhooks.verify_webhook_token.assert_called_once()
    if outcome in {"test", "disabled"}:
        assert result["status"] == ("success" if outcome == "test" else "ignored")
        h.webhooks.trakt.sync_collection.assert_not_awaited()
        enqueue.assert_not_called()
        assert h.webhooks.scrobble_stats["collections"] == 0
    else:
        h.webhooks.trakt.sync_collection.assert_awaited_once_with(payload)
        assert enqueue.call_args.args[:2] == ("sync_collection", payload)
        assert enqueue.call_args.kwargs["username"] == "default"
        assert result["status"] == ("error" if outcome == "exception" else "success")
        assert h.webhooks.scrobble_stats["collections"] == (0 if outcome == "exception" else 1)
        await h.events.drain()
        assert h.webhooks.notifier.dispatch.await_count == (0 if outcome == "exception" else 1)


@pytest.mark.parametrize("source", ["sonarr", "radarr"])
@pytest.mark.asyncio
async def test_collection_secret_check_precedes_payload_decoding(handlers, source):
    h = handlers
    h.webhooks.verify_webhook_token.side_effect = HTTPException(status_code=401, detail="Invalid secret")
    read = AsyncMock(side_effect=AssertionError("decoded unauthorized payload"))
    with pytest.raises(HTTPException) as exc:
        await getattr(h.webhooks, f"{source}_webhook")(Request({"type": "http"}, receive=read))
    assert exc.value.status_code == 401
    read.assert_not_awaited()


def test_runtime_preserves_model_parser_and_automation_compatibility_exports():
    from app import emby_parser, jellyfin_parser, plex_parser
    from app import runtime as implementation
    from app.clients import sonarr_client

    expected = {
        "parse_plex_webhook": plex_parser.parse_plex_webhook,
        "parse_jellyfin_webhook": jellyfin_parser.parse_jellyfin_webhook,
        "parse_emby_webhook": emby_parser.parse_emby_webhook,
        "parse_sonarr_webhook": sonarr_client.parse_sonarr_webhook,
        "parse_radarr_webhook": sonarr_client.parse_radarr_webhook,
        "AutomationRuleError": automation.AutomationRuleError,
        "AutomationRulesManager": automation.AutomationRulesManager,
        "JSONResponse": settings.JSONResponse,
    }
    for module, names in [
        (queue, ["QueuePruneRequest"]),
        (
            settings,
            [
                "SettingsToggleRequest",
                "SettingsUpdateRequest",
                "NotificationTestRequest",
                "NotificationRoutePreviewRequest",
            ],
        ),
        (automation, ["AutomationEvaluationRequest", "AutomationRulesPreviewRequest", "AutomationReviewDecision"]),
        (webhooks, ["TestWebhookRequest", "ReplayWebhookRequest"]),
    ]:
        expected.update({name: getattr(module, name) for name in names})
    for name, value in expected.items():
        assert getattr(implementation, name) is value
