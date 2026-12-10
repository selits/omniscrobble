"""Recovery snapshots and probes through explicit dependencies, without runtime."""

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse

from app.routes.recovery import RecoveryConnectionTestRequest, RecoveryHandlers, router
from app.services.crypto_manager import CryptoManager
from app.services.recovery_diagnostics import RecoveryDiagnostics
from app.services.token_health_monitor import TokenHealthMonitor
from tests.test_media_events import events as events


@pytest.fixture
def recovery(events, monkeypatch):
    p, services = events.processor, events.services
    diag = RecoveryDiagnostics(
        config=p.config,
        settings_mgr=services.settings,
        queue_mgr=services.queue,
        incognito_mgr=services.incognito,
        trackers=services.trackers,
        user_mgr=services.users,
        multi_tracker=services.multi_tracker,
        notifier=services.notifications,
        compatibility_mgr=services.compatibility,
        watch_list_mgr=services.watch_lists,
        automation_rules_mgr=services.automation_rules,
        dashboard_auth_mgr=services.auth,
        webhook_debugger=services.webhook_debugger,
        token_health_mgr=TokenHealthMonitor(p.config, notifications=p.notifier, clock=lambda: 1_700_000_000.0),
        sonarr=services.sonarr,
        logger=p.logger,
        now=p.now,
        get_cached_trakt_profile=AsyncMock(return_value={"username": "fixture-user"}),
        get_uptime_str=lambda: "1m",
        scrobble_stats={"total": 3},
        APP_VERSION="3.5.0",
        environment={},
        worker_tasks=services.worker_tasks,
        worker_states=services.worker_status,
        dispatch_state=services.dispatch_status,
    )
    monkeypatch.setattr(diag.notifier, "get_status", lambda: {"discord": True})
    handlers = RecoveryHandlers(
        diagnostics=diag,
        is_admin_request=Mock(return_value=True),
        get_multi_trackers_status=AsyncMock(
            return_value={"trackers": {"trakt": {"enabled": True, "authenticated": True}}}
        ),
        test_sync_connection=AsyncMock(return_value={"status": "connected"}),
        test_arr_connection=AsyncMock(return_value={"status": "connected"}),
        test_notification_channel=AsyncMock(return_value={"success": True}),
    )
    return SimpleNamespace(diag=diag, handlers=handlers, events=events)


def check(snapshot, name):
    return next(row for row in snapshot["checks"] if row["id"] == name)


@pytest.mark.asyncio
async def test_worker_owner_uses_live_registry_and_keeps_other_owner_inactive(recovery):
    h = recovery
    for name in ("queue", "token_monitor", "heartbeat"):
        h.diag.worker_tasks[name] = h.events.owner.create_task(asyncio.Event().wait())
    empty = replace(h.diag, worker_tasks={})
    first = check(h.diag.recovery_health(), "workers")
    second = check(empty.recovery_health(), "workers")
    assert first["status"] == "healthy" and second["status"] == "warning"
    assert {row["name"] for row in first["workers"] if row["status"] == "healthy"} == {
        "Queue Worker",
        "Token Monitor",
        "Scrobble Heartbeat Worker",
    }
    h.diag.worker_tasks["heartbeat"].cancel()
    await asyncio.gather(h.diag.worker_tasks["heartbeat"], return_exceptions=True)
    assert check(h.diag.recovery_health(), "workers")["status"] == "warning"


@pytest.mark.parametrize(
    "key,label,threshold,can_go_stale",
    [
        ("queue", "Queue Worker", 60, True),
        ("heartbeat", "Scrobble Heartbeat Worker", 300, True),
        ("digest", "Weekly Digest Worker", 300, True),
        ("token_monitor", "Token Monitor", 20 * 3600, True),
        ("partner_refresh", "Partner Refresh Worker", 60 * 3600, True),
        ("acquisition", "Arr Watchlist Worker", 300, True),
        ("cloud_sync", "Background Cloud Sync", 5 * 3600, True),
        ("reconciliation", "Reverse Sync Worker", 7 * 24 * 3600, False),
    ],
)
@pytest.mark.asyncio
async def test_worker_health_uses_each_cycle_limit_and_exempts_signal_waits(
    recovery, key, label, threshold, can_go_stale
):
    h = recovery
    services = h.events.services
    h.diag.config.QUEUE_RETRY_INTERVAL = 5
    h.diag.config.ARR_WATCHLIST_INTERVAL = 60
    h.diag.config.BACKGROUND_CLOUD_SYNC_INTERVAL_HOURS = 1
    services.worker_tasks[key] = h.events.owner.create_task(asyncio.Event().wait())
    services.worker_status[key] = {"status": "running", "last_heartbeat_monotonic": 100.0}
    now = 100.0 + threshold

    def current():
        row = check(replace(h.diag, monotonic=lambda: now).recovery_health(), "workers")
        return next(worker for worker in row["workers"] if worker["name"] == label)

    assert current()["status"] == "healthy"
    now += 1
    assert current()["status"] == ("stale" if can_go_stale else "healthy")
    assert current()["heartbeat_age_seconds"] == threshold + 1
    services.worker_status[key].update(status="restarting", restart_count=2)
    assert current()["status"] == "restarting" and current()["restart_count"] == 2
    services.worker_status[key].update(status="running", last_heartbeat_monotonic=now)
    assert current()["status"] == "healthy" and current()["heartbeat_age_seconds"] == 0


@pytest.mark.parametrize(
    "pending_age,failure_age,status,summary_fragment",
    [
        (300, None, "healthy", "No recent"),
        (301, None, "warning", "over five minutes"),
        (None, 3600, "warning", "last hour"),
        (None, 3601, "healthy", "No recent"),
        (301, 1, "warning", "over five minutes"),
    ],
)
def test_background_dispatch_health_uses_warning_windows(recovery, pending_age, failure_age, status, summary_fragment):
    now = 5000
    recovery.events.services.dispatch_status.update(
        oldest_pending_monotonic=now - pending_age if pending_age is not None else None,
        last_failure_monotonic=now - failure_age if failure_age is not None else None,
        pending=int(pending_age is not None),
        failed=int(failure_age is not None),
        completed=4,
        cancelled=2,
    )
    diag = replace(recovery.diag, monotonic=lambda: now)
    row = check(diag.recovery_health(), "background_dispatches")
    assert row["status"] == status and summary_fragment in row["summary"]
    assert row["dispatches"]["oldest_pending_age_seconds"] == pending_age
    assert row["dispatches"]["last_failure_age_seconds"] == failure_age
    assert row["dispatches"]["completed"] == 4 and row["dispatches"]["cancelled"] == 2


def test_encrypted_source_uses_owned_crypto_without_legacy_default(recovery, monkeypatch):
    from app.services import crypto_manager

    h = recovery
    h.diag.settings_mgr._crypto = CryptoManager("owned-encryption-fixture")
    h.diag.settings_mgr.set_server_enabled("plex", True)
    assert json.loads(h.diag.settings_mgr.settings_file.read_text())["encrypted"] is True
    forbidden = Mock(side_effect=AssertionError("Legacy crypto accessed"))
    monkeypatch.setattr(crypto_manager, "_legacy_default", forbidden)
    result = h.diag.configuration_diagnostics([])
    listener = next(row for row in result["effective_settings"] if row["name"] == "Plex listener")
    assert listener["source"] == "runtime settings"
    forbidden.assert_not_called()


def test_configuration_source_precedence_and_redaction(recovery):
    h = recovery
    h.diag.environment = {"PLEX_ENABLED": "true", "SCROBBLE_THRESHOLD": "70", "SCROBBLE_MODE": "scrobble"}
    h.diag.settings_mgr.crypto.write_secure_json(h.diag.settings_mgr.settings_file, {"servers": {"plex": False}})
    result = h.diag.configuration_diagnostics([])
    sources = {row["name"]: row["source"] for row in result["effective_settings"]}
    assert sources["Plex listener"] == "runtime settings"
    assert sources["Episode scrobble threshold"] == sources["Scrobble mode"] == "environment"
    assert sources["Movie scrobble threshold"] == "application default"


def test_missing_external_url_is_reported_when_server_features_are_enabled(recovery, monkeypatch):
    h = recovery
    h.diag.config.EXTERNAL_URL = ""
    monkeypatch.setattr(h.diag.settings_mgr, "is_server_enabled", lambda server: server == "plex")
    result = h.diag.configuration_diagnostics([])
    finding = next(row for row in result["findings"] if row["code"] == "external_url_missing")
    assert finding["setting"] == "external_url"
    assert "localhost" not in json.dumps(result)
    external = next(row for row in result["effective_settings"] if row["name"] == "External Server URL")
    assert external == {"name": "External Server URL", "value": "not configured", "source": "unset"}

    monkeypatch.setattr(h.diag.settings_mgr, "is_server_enabled", lambda _server: False)
    monkeypatch.setattr(h.diag.notifier, "get_status", lambda: {})
    result = h.diag.configuration_diagnostics([])
    assert "external_url_missing" not in {row["code"] for row in result["findings"]}


def test_configuration_findings_do_not_expose_credentials_or_hosts(recovery, monkeypatch):
    h = recovery
    settings = {
        "rules": {"scrobble_threshold": "invalid", "movie_scrobble_threshold": 101, "min_duration_seconds": -1},
        "notifications": {
            "weekly_digest_day": "invalid",
            "weekly_digest_hour": 30,
            "telegram_bot_token": "credential-fixture",
            "weekly_digest_enabled": True,
        },
        "arr": {"sonarr_url": "https://private.invalid", "auto_add_from_watchlist": True},
        "trackers": {"trakt": False},
        "credentials": {"trakt": {"client_secret": "credential-fixture"}},
    }
    monkeypatch.setattr(h.diag.settings_mgr, "get_all_settings", lambda **kwargs: settings)
    monkeypatch.setattr(h.diag.notifier, "get_status", lambda: {})
    h.diag.config.SCROBBLE_MODE = "invalid"
    result = h.diag.configuration_diagnostics([])
    codes = {row["code"] for row in result["findings"]}
    assert {
        "invalid_scrobble_mode",
        "invalid_threshold",
        "threshold_out_of_range",
        "negative_min_duration",
        "invalid_digest_day",
        "invalid_digest_hour",
        "incomplete_notification",
        "incomplete_arr_connection",
        "arr_automation_unconfigured",
        "configured_tracker_disabled",
        "digest_without_channel",
    } <= codes
    assert "credential-fixture" not in json.dumps(result) and "private.invalid" not in json.dumps(result)


def test_future_queue_snapshot_bypasses_counts_and_preserves_read_only_shape(recovery, monkeypatch):
    h = recovery
    monkeypatch.setattr(h.diag.queue_mgr, "_future_schema_version", 999)
    forbidden = Mock(side_effect=AssertionError("Future queue read"))
    monkeypatch.setattr(h.diag.queue_mgr, "get_all_count", forbidden)
    result = h.diag.recovery_health()
    assert result["read_only"] is True and result["checked_at"] == "2023-11-14T22:13:20+00:00"
    assert check(result, "queue")["status"] == "unsupported"
    assert all(
        {"id", "label", "status", "summary", "next_action", "last_checked"} <= row.keys() for row in result["checks"]
    )
    forbidden.assert_not_called()


@pytest.mark.asyncio
async def test_public_health_and_token_cycle_use_owned_dependencies(recovery, monkeypatch):
    h = recovery
    monkeypatch.setattr(h.diag.trackers.trakt, "get_token_info", lambda: {"healthy": True})
    health = await h.diag.health_check()
    assert health["trakt_user"] == "fixture-user" and health["uptime"] == "1m"
    assert health["stats"] == {"total": 3} and health["version"] == "3.5.0"
    cycle = AsyncMock(return_value={"healthy": True})
    monkeypatch.setattr(h.diag.token_health_mgr, "run_check_cycle", cycle)
    assert await h.diag.token_health() == {"healthy": True}
    assert cycle.call_args.kwargs == {
        "trakt_client": h.diag.trackers.trakt,
        "simkl_client": h.diag.trackers.simkl,
        "mal_client": h.diag.trackers.mal,
        "user_mgr": h.diag.user_mgr,
    }


@pytest.mark.parametrize(
    "integration", ["plex", "jellyfin", "emby", "sonarr", "radarr", "overseerr", "trackers", "notification:discord"]
)
@pytest.mark.asyncio
async def test_explicit_probe_routes_to_the_existing_owned_callback(recovery, integration):
    h = recovery
    result = await h.handlers.test_recovery_connection(
        RecoveryConnectionTestRequest(integration=" " + integration.upper() + " "), None
    )
    assert result == {
        "integration": integration,
        "status": "connected",
        "message": "Service responded successfully.",
        "checked_at": "2023-11-14T22:13:20+00:00",
    }
    if integration in {"plex", "jellyfin", "emby"}:
        assert h.handlers.test_sync_connection.call_args.args[0].server == integration
    elif integration in {"sonarr", "radarr", "overseerr"}:
        assert h.handlers.test_arr_connection.call_args.args[0].app == integration
    elif integration == "trackers":
        h.handlers.get_multi_trackers_status.assert_awaited_once()
    else:
        assert h.handlers.test_notification_channel.call_args.args[0] == "discord"


@pytest.mark.parametrize("value", ["invalid", "notification:invalid"])
@pytest.mark.asyncio
async def test_invalid_probe_is_rejected_before_callbacks(recovery, value):
    h = recovery
    with pytest.raises(HTTPException) as caught:
        await h.handlers.test_recovery_connection(RecoveryConnectionTestRequest(integration=value), None)
    assert caught.value.status_code == 400
    h.handlers.test_sync_connection.assert_not_awaited()
    h.handlers.test_notification_channel.assert_not_awaited()


@pytest.mark.parametrize(
    "value,expected",
    [
        ({"status": "connected", "server": "private", "token": "private"}, "connected"),
        ({"success": True}, "failed"),
        (JSONResponse({"token": "private"}), "connected"),
        (JSONResponse({"token": "private"}, status_code=400), "failed"),
        (None, "failed"),
    ],
)
@pytest.mark.asyncio
async def test_probe_shaping_preserves_success_rules_and_omits_upstream_details(recovery, value, expected):
    h = recovery
    h.handlers.test_sync_connection.return_value = value
    result = await h.handlers.test_recovery_connection(RecoveryConnectionTestRequest(integration="plex"), None)
    assert result["status"] == expected and "private" not in json.dumps(result)


@pytest.mark.parametrize("error", [HTTPException(503, "private-error"), RuntimeError("private-error")])
@pytest.mark.asyncio
async def test_probe_failure_returns_redacted_message_and_does_not_record_success(recovery, monkeypatch, error):
    h = recovery
    h.handlers.test_arr_connection.side_effect = error
    record = Mock()
    monkeypatch.setattr(h.diag.compatibility_mgr, "record_integration_check", record)
    result = await h.handlers.test_recovery_connection(RecoveryConnectionTestRequest(integration="sonarr"), None)
    assert result["status"] == "failed" and "private-error" not in json.dumps(result)
    record.assert_not_called()


@pytest.mark.parametrize(
    "rows,expected",
    [
        ({}, "failed"),
        ({"enabled": False, "authenticated": True}, "failed"),
        ({"enabled": True, "authenticated": True}, "connected"),
        ({"enabled": True, "configured": True}, "connected"),
        ({"enabled": True, "authenticated": True, "status": "unauthorized"}, "failed"),
    ],
)
@pytest.mark.asyncio
async def test_tracker_probe_requires_enabled_connected_nonfailed_rows(recovery, rows, expected):
    h = recovery
    h.handlers.get_multi_trackers_status.return_value = {"trackers": {"trakt": rows}}
    result = await h.handlers.test_recovery_connection(RecoveryConnectionTestRequest(integration="trackers"), None)
    assert result["status"] == expected


@pytest.mark.asyncio
async def test_removed_notification_configuration_never_sends_probe(recovery, monkeypatch):
    h = recovery
    monkeypatch.setattr(h.diag.notifier, "get_status", lambda: {})
    result = await h.handlers.test_recovery_connection(
        RecoveryConnectionTestRequest(integration="notification:discord"), None
    )
    assert result["status"] == "failed" and "no longer configured" in result["message"]
    h.handlers.test_notification_channel.assert_not_awaited()


@pytest.mark.parametrize(
    "path,method", [("/api/health/recovery", "get"), ("/api/health/recovery/test", "post"), ("/tokens", "get")]
)
@pytest.mark.asyncio
async def test_http_admin_gate_precedes_snapshots_or_active_checks(recovery, monkeypatch, path, method):
    h = recovery
    h.handlers.is_admin_request.return_value = False
    forbidden = Mock(side_effect=AssertionError("Unauthorized snapshot"))
    monkeypatch.setattr(h.diag, "recovery_health", forbidden)
    app = FastAPI()
    app.include_router(router)
    app.state.recovery_health_handler = h.handlers.get_recovery_health
    app.state.recovery_connection_test_handler = h.handlers.test_recovery_connection
    app.get("/tokens")(h.handlers.get_token_health)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
        response = await client.request(
            method.upper(), path, **({"json": {"integration": "plex"}} if method == "post" else {})
        )
    assert response.status_code == 401
    forbidden.assert_not_called()
    h.handlers.test_sync_connection.assert_not_awaited()
