"""Two complete production HTTP applications must never share private state."""

import asyncio
import io
import json
import logging
import time
import zipfile
from contextlib import AsyncExitStack
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest

from app.application import create_production_app
from tests.helpers import drain_runtime_tasks, make_async_test_client
from tests.test_composition import owned_config


def make_config(directory, label):
    config = owned_config(directory)
    config.WEBHOOK_SECRET = f"{label}-webhook-fixture"
    config.TRAKT_CLIENT_ID = f"{label}-client-fixture"
    config.PLEX_ENABLED = True
    config.SCROBBLE_MODE = "watched_only"
    config.ANIME_AUTO_DETECT = False
    config.AUTO_ADD_FROM_WATCHLIST = False
    config.BACKGROUND_CLOUD_SYNC_INTERVAL_HOURS = 0
    return config


@pytest.mark.asyncio
async def test_jellyfin_incognito_recovery_preserves_protection_for_both_trackers(tmp_path):
    config = make_config(tmp_path, "incognito-restart")
    config.SIMKL_CLIENT_ID = "fixture-simkl-client"
    config.SIMKL_API_URL = "https://simkl.example.test"
    config.TRAKT_API_URL = "https://trakt.example.test"
    now = time.time()
    sends = []
    expected_delivery = [("simkl.example.test", "/sync/history"), ("trakt.example.test", "/scrobble/stop")]

    def handle_tracker(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        sends.append((request.url.host, request.url.path))
        if request.url.path == "/scrobble/stop":
            return httpx.Response(201, json={"action": "scrobble"})
        assert request.url.path == "/sync/history"
        return httpx.Response(201, json={"added": {"episodes": 1}})

    def start_app():
        return create_production_app(
            config, version="3.5.0", clock=lambda: now, transport_factory=lambda: httpx.MockTransport(handle_tracker)
        )

    auth_headers = {"x-webhook-secret": config.WEBHOOK_SECRET}
    payload = {
        "NotificationType": "PlaybackStop",
        "PlayedToCompletion": True,
        "ServerId": "fixture-server",
        "UserId": "fixture-private-user",
        "NotificationUsername": "watcher-display",
        "PlaySessionId": "private-session",
        "RunTimeTicks": 1000000000,
        "PlaybackPositionTicks": 950000000,
        "Item": {
            "Id": "fixture-episode",
            "Type": "Episode",
            "Name": "Fixture episode",
            "SeriesName": "Fixture series",
            "ParentIndexNumber": 1,
            "IndexNumber": 2,
            "ProviderIds": {"Trakt": "123"},
        },
    }
    first = start_app()
    try:
        runtime = first.state.runtime
        runtime.settings_mgr.set_server_enabled("jellyfin", True)
        runtime.settings_mgr.set_tracker_enabled("simkl", True)
        for tracker in (runtime.trakt, runtime.simkl):
            tracker.save_tokens({"access_token": "fixture-access", "created_at": int(now), "expires_in": 604_800})
        auth = runtime.dashboard_auth_mgr
        for owner, user in (("private-viewer", "fixture-private-user"), ("other-viewer", "fixture-other-user")):
            auth.create_account(owner, "synthetic-password")
            auth.bind_media_account(owner, "jellyfin", "fixture-server", user)
        async with make_async_test_client(first, headers=auth_headers) as client:
            backup = await client.get("/api/backup")
            assert backup.status_code == 200
            runtime.incognito_mgr.activate_pause("personal", "private-viewer")
            private = await client.post("/webhook/jellyfin", json=payload)
            assert private.json()["status"] == "ignored"
            await drain_runtime_tasks(runtime)
            assert not sends
            other = await client.post(
                "/webhook/jellyfin",
                json={**payload, "UserId": "fixture-other-user", "PlaySessionId": "other-session"},
            )
            assert other.json()["status"] == "success", other.text
            await drain_runtime_tasks(runtime)
            assert sorted(sends) == expected_delivery
        now += 60
        assert runtime.incognito_mgr.resume_pause("personal", "private-viewer")
    finally:
        await first.state.runtime.aclose()

    now += 60
    restarted = start_app()
    try:
        runtime = restarted.state.runtime
        async with make_async_test_client(restarted, headers=auth_headers) as client:
            restored = await client.post(
                "/api/restore", files={"backup_file": ("incognito.zip", backup.content, "application/zip")}
            )
            assert restored.status_code == 200, restored.text
            assert "data/incognito.db" in restored.json()["restored"]
            late = await client.post("/webhook/jellyfin", json=payload)
            assert late.json()["status"] == "ignored"
            ambiguous_rewatch = await client.post(
                "/webhook/jellyfin", json={**payload, "PlaySessionId": "rewatch-session"}
            )
            assert ambiguous_rewatch.json()["status"] == "ignored"
            await drain_runtime_tasks(runtime)
            assert not runtime.webhook_debugger.get_history()
            assert sorted(sends) == expected_delivery
            other_rewatch = await client.post(
                "/webhook/jellyfin",
                json={**payload, "UserId": "fixture-other-user", "PlaySessionId": "other-rewatch"},
            )
            assert other_rewatch.json()["status"] == "success", other_rewatch.text
            await drain_runtime_tasks(runtime)
            assert sorted(sends) == sorted(expected_delivery * 2)

            confirmed_session = {**payload, "PlaySessionId": "confirmed-rewatch"}
            await client.post(
                "/webhook/jellyfin",
                json={
                    **confirmed_session,
                    "NotificationType": "PlaybackStart",
                    "PlayedToCompletion": False,
                    "UtcTimestamp": datetime.fromtimestamp(now + 0.1, timezone.utc).isoformat(),
                },
            )
            now += 30
            confirmed_rewatch = await client.post("/webhook/jellyfin", json=confirmed_session)
            assert confirmed_rewatch.json()["status"] == "success", confirmed_rewatch.text
            await drain_runtime_tasks(runtime)
            assert sorted(sends) == sorted(expected_delivery * 3)

            legacy = io.BytesIO()
            with zipfile.ZipFile(io.BytesIO(backup.content)) as current, zipfile.ZipFile(legacy, "w") as archive:
                archive.writestr("data/settings.json", current.read("data/settings.json"))
            legacy_restore = await client.post(
                "/api/restore", files={"backup_file": ("legacy.zip", legacy.getvalue(), "application/zip")}
            )
            assert legacy_restore.status_code == 200, legacy_restore.text
    finally:
        await restarted.state.runtime.aclose()

    recovered = start_app()
    try:
        async with make_async_test_client(recovered, headers=auth_headers) as client:
            status = (await client.get("/api/incognito/status")).json()
            assert status["protection_coverage"] == "incomplete"
            assert status["viewing_held"] is True
            ordinary_viewing = await client.post(
                "/webhook/jellyfin",
                json={**payload, "UserId": "fixture-other-user", "PlaySessionId": "post-legacy-session"},
            )
            assert ordinary_viewing.json()["status"] == "ignored"
            runtime = recovered.state.runtime
            await drain_runtime_tasks(runtime)
            assert sorted(sends) == sorted(expected_delivery * 3)
            assert not runtime.webhook_debugger.get_history()
    finally:
        await recovered.state.runtime.aclose()


@pytest.mark.asyncio
async def test_complete_http_apps_isolate_dispatch_credentials_history_metrics_settings_and_profile_cache(tmp_path):
    requests = {"first": [], "second": []}
    applications = []
    try:
        for label in requests:
            config = make_config(tmp_path / label, label)

            def transport(request, owner=label):
                requests[owner].append(request)
                if request.url.path == "/users/settings":
                    return httpx.Response(200, json={"user": {"username": owner}})
                if request.url.path == "/scrobble/stop":
                    return httpx.Response(200, json={"action": "scrobble"})
                assert request.url.path == "/sync/history", request.url
                return httpx.Response(200, json={"added": {"movies": 1}})

            app = create_production_app(
                config,
                version="3.5.0",
                transport_factory=lambda handler=transport: httpx.MockTransport(handler),
            )
            assert app.state.config is not config
            assert app.state.config.CO_WATCH_SHOWS is not config.CO_WATCH_SHOWS
            applications.append(app)
            runtime = app.state.runtime
            runtime.trakt.save_tokens(
                {"access_token": f"{label}-access-fixture", "created_at": int(time.time()), "expires_in": 30 * 86400}
            )

        one, two = applications
        baseline = Path(__file__).resolve().parents[1] / "docs/baselines/cq0-2026-11-30/openapi.json"
        expected_openapi = json.loads(baseline.read_text())
        expected_openapi["components"]["schemas"]["CrossSyncExecuteRequest"]["properties"]["scan_id"] = {
            "anyOf": [{"type": "string"}, {"type": "null"}],
            "title": "Scan Id",
        }
        expected_openapi["components"]["schemas"]["SettingsUpdateRequest"]["properties"]["letterboxd_local_diary"] = {
            "anyOf": [{"type": "boolean"}, {"type": "null"}],
            "title": "Letterboxd Local Diary",
        }
        assert one.openapi() == two.openapi() == expected_openapi
        async with (
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=one),
                base_url="http://testserver",
                headers={"x-webhook-secret": one.state.config.WEBHOOK_SECRET},
            ) as first,
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=two),
                base_url="http://testserver",
                headers={"x-webhook-secret": two.state.config.WEBHOOK_SECRET},
            ) as second,
        ):
            for client, label in [(first, "first"), (second, "second")]:
                assert (await client.get("/api/health/details")).json()["trakt_user"] == label
                assert (await client.get("/api/health/details")).json()["trakt_user"] == label
                assert len(requests[label]) == 1  # The cache belongs to this app only.
            result = await first.post(
                "/api/scrobble",
                json={
                    "title": "First private movie",
                    "media_type": "movie",
                    "action": "scrobble",
                    "progress": 100,
                    "ids": {"trakt": 123},
                    "user": "casey",
                },
            )
            assert result.status_code == 200
            assert result.json()["status"] == "success", result.text
            if one.state.runtime.pending_tasks:
                await asyncio.gather(*one.state.runtime.pending_tasks)
            history = (await first.get("/api/events")).json()
            assert history["total"] == 1
            assert history["events"][0]["title"] == "First private movie (N/A)"
            assert (await second.get("/api/events")).json()["total"] == 0
            assert one.state.runtime.scrobble_stats["total"] == 1
            assert two.state.runtime.scrobble_stats["total"] == 0
            assert (
                'plex_trakt_scrobbles_total{media_type="movie",status="success"} 1'
                in (await first.get("/metrics")).text
            )
            assert (
                'plex_trakt_scrobbles_total{media_type="movie",status="success"} 1'
                not in (await second.get("/metrics")).text
            )
            one.state.runtime.settings_mgr.update_notifications({"ntfy_url": "https://first.invalid/private"})
            assert two.state.runtime.settings_mgr.get_custom_notifications().get("ntfy_url") is None
            forbidden = await second.post(
                "/api/stats/reset", headers={"x-webhook-secret": one.state.config.WEBHOOK_SECRET}
            )
            assert forbidden.status_code == 401
            assert len(requests["first"]) == 2 and len(requests["second"]) == 1
            for owner, outgoing in requests.items():
                assert all(r.headers["authorization"] == f"Bearer {owner}-access-fixture" for r in outgoing)
                assert all(r.headers["trakt-api-key"] == f"{owner}-client-fixture" for r in outgoing)
            assert not two.state.runtime.EVENTS_FILE.exists()
            assert json.loads(one.state.runtime.EVENTS_FILE.read_text())[0]["title"] == "First private movie (N/A)"
    finally:
        for app in applications:
            await app.state.runtime.aclose()


@pytest.mark.asyncio
async def test_complete_apps_keep_accounts_sessions_logs_and_pending_dispatch_tasks_separate(tmp_path):
    one = create_production_app(make_config(tmp_path / "one", "one"), version="3.5.0")
    two = create_production_app(make_config(tmp_path / "two", "two"), version="3.5.0")
    try:
        one.state.config.CO_WATCH_USER = "first-private-partner"
        assert two.state.config.CO_WATCH_USER != "first-private-partner"
        one.state.runtime.dashboard_auth_mgr.create_account("casey", "first password")
        two.state.runtime.dashboard_auth_mgr.create_account("casey", "second password")
        async with (
            httpx.AsyncClient(transport=httpx.ASGITransport(app=one), base_url="http://testserver") as first,
            httpx.AsyncClient(transport=httpx.ASGITransport(app=two), base_url="http://testserver") as second,
        ):
            assert (
                await first.post("/api/account/login", json={"username": "casey", "password": "first password"})
            ).status_code == 200
            assert (
                await second.post("/api/account/login", json={"username": "casey", "password": "first password"})
            ).status_code == 401
            assert (
                await second.post("/api/account/login", json={"username": "casey", "password": "second password"})
            ).status_code == 200
            cookie = first.cookies["dashboard_session"]
            assert (
                await second.get("/api/account/me", headers={"cookie": f"dashboard_session={cookie}"})
            ).status_code == 401
            assert (await first.get("/api/account/me")).json()["username"] == "casey"
        for runtime, label in [(one.state.runtime, "first private log"), (two.state.runtime, "second private log")]:
            with runtime.log_mgr.capture_context():
                logging.getLogger("app-isolation").warning(label)
        assert "first private log" in "\n".join(one.state.runtime.log_mgr.get_buffer_logs())
        assert "second private log" not in "\n".join(one.state.runtime.log_mgr.get_buffer_logs())
        assert "first private log" not in "\n".join(two.state.runtime.log_mgr.get_buffer_logs())
        second_client = two.state.runtime.simkl.get_client()
        first_task = one.state.runtime.create_task(asyncio.Event().wait())
        second_task = two.state.runtime.create_task(asyncio.Event().wait())
        await one.state.runtime.aclose()
        assert first_task.cancelled()
        assert not second_task.done()
        assert not second_client.is_closed
    finally:
        await one.state.runtime.aclose()
        await two.state.runtime.aclose()


@pytest.mark.asyncio
async def test_complete_app_lifespans_keep_workers_and_clients_owned_on_startup_failure(tmp_path, monkeypatch):
    one = create_production_app(make_config(tmp_path / "one", "one"), version="3.5.0")
    two = create_production_app(make_config(tmp_path / "two", "two"), version="3.5.0")

    async def wait():
        await asyncio.Event().wait()

    for app in [one, two]:
        runtime = app.state.runtime
        for name in (
            "queue_worker_loop",
            "reverse_sync_worker_loop",
            "scrobble_heartbeat_worker_loop",
            "weekly_digest_worker_loop",
            "partner_token_refresh_loop",
            "token_monitor_worker_loop",
        ):
            monkeypatch.setattr(runtime, name, wait)
    first_client = one.state.runtime.simkl.get_client()
    second_client = two.state.runtime.simkl.get_client()
    captured = []

    def fail():
        captured.extend(two.state.services.worker_tasks.values())
        raise RuntimeError("second startup failed")

    monkeypatch.setattr(two.state.runtime.trakt, "get_token_info", fail)
    try:
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(one.router.lifespan_context(one))
            first_workers = list(one.state.services.worker_tasks.values())
            with pytest.raises(RuntimeError, match="second startup failed"):
                async with two.router.lifespan_context(two):
                    pytest.fail("failed startup reached yield")
            assert captured and all(task.cancelled() for task in captured)
            assert all(not task.done() for task in first_workers)
            assert not first_client.is_closed
            assert second_client.is_closed
        assert all(task.cancelled() for task in first_workers)
    finally:
        await one.state.runtime.aclose()
        await two.state.runtime.aclose()


@pytest.mark.asyncio
async def test_complete_runtime_uses_its_injected_clock(tmp_path):
    clock = [1_700_000_000.0]
    monotonic = [10.0]
    app = create_production_app(
        make_config(tmp_path, "clock"), version="3.5.0", clock=lambda: clock[0], monotonic=lambda: monotonic[0]
    )
    try:
        assert app.state.runtime.now(timezone.utc).isoformat() == "2023-11-14T22:13:20+00:00"
        assert app.state.runtime.get_uptime_str() == "0s"
        clock[0] += 65
        assert app.state.runtime.get_uptime_str() == "1m 5s"
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
            headers={"x-webhook-secret": app.state.config.WEBHOOK_SECRET},
        ) as client:
            initial = (await client.get("/api/arr/config")).json()["sonarr"]["default_root"]
            app.state.runtime.settings_mgr.update_arr_settings({"sonarr_root_folder": "/library"})
            assert (await client.get("/api/arr/config")).json()["sonarr"]["default_root"] == initial
            monotonic[0] += 301
            assert (await client.get("/api/arr/config")).json()["sonarr"]["default_root"] == "/library"
    finally:
        await app.state.runtime.aclose()


@pytest.mark.parametrize("measured_start", [False, True], ids=["missing-offset", "explicit-zero"])
@pytest.mark.asyncio
async def test_plex_zero_progress_incident_replay_observes_actual_trakt_requests(tmp_path, measured_start):
    config = make_config(tmp_path, "incident-replay")
    config.SCROBBLE_MODE = "scrobble"
    config.TRAKT_API_URL = "https://trakt.example.test"
    config.PLEX_ALLOWED_USERS = ["fixture-viewer"]
    config.SIMKL_ENABLED = False
    initial = 1_700_000_000
    now = initial
    writes = []
    watched = []

    def trakt(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/users/settings":
            return httpx.Response(200, json={"user": {"username": "primary-fixture"}})
        assert request.headers["authorization"] == "Bearer primary-access-fixture"
        payload = json.loads(request.content)
        path = request.url.path
        writes.append((path, payload.get("progress")))
        if path == "/scrobble/stop" and payload["progress"] >= 80:
            watched.append("stop")
        elif path == "/sync/history":
            watched.append("history")
        return httpx.Response(201, json={"action": "pause" if path == "/scrobble/stop" else "start"})

    app = create_production_app(
        config, version="3.5.0", clock=lambda: now, transport_factory=lambda: httpx.MockTransport(trakt)
    )
    runtime = app.state.runtime
    runtime.trakt.save_tokens({"access_token": "primary-access-fixture", "created_at": initial, "expires_in": 172800})
    runtime.settings_mgr.update_rules_settings({"episode_scrobble_threshold": 80})
    payload = {
        "user": True,
        "Account": {"id": 1, "title": "fixture-viewer"},
        "Server": {"uuid": "fixture-server"},
        "Player": {"uuid": "fixture-player", "title": "Fixture player"},
        "Metadata": {
            "type": "episode",
            "title": "Fixture episode",
            "grandparentTitle": "Fixture series",
            "parentIndex": 1,
            "index": 2,
            "ratingKey": "23",
            "duration": 1_200_000,
        },
    }
    headers = {"x-webhook-secret": config.WEBHOOK_SECRET}
    try:
        async with make_async_test_client(app) as client:
            for offset, event in ((0, "media.play"), (16, "media.pause"), (50, "media.resume"), (282, "media.pause")):
                now = initial + offset
                incoming = {**payload, "event": event}
                if measured_start and event == "media.play":
                    incoming["Metadata"] = {**payload["Metadata"], "viewOffset": 0}
                response = await client.post("/webhook", headers=headers, json=incoming)
                assert response.status_code == 200
            now = initial + 1245
            response = await client.post("/webhook", headers=headers, json={**payload, "event": "media.scrobble"})
            assert response.json() == {
                "status": "deferred",
                "reason": "below_completion_threshold",
                "progress": 0,
                "threshold": 80,
            }
            now = initial + 1372
            payload["Metadata"]["viewOffset"] = 0
            response = await client.post("/webhook", headers=headers, json={**payload, "event": "media.stop"})
            assert response.json()["action"] == "playback_stopped"
            await drain_runtime_tasks(runtime)
    finally:
        await runtime.aclose()
    expected_writes = [("/scrobble/start", 0), ("/scrobble/start", 0)] if measured_start else []
    assert writes == expected_writes
    assert watched == []


@pytest.mark.asyncio
@pytest.mark.parametrize("routed", [False, True])
@pytest.mark.parametrize("stop_outcome", ["accepted", "rate_limited", "reported_completed"])
async def test_simkl_early_stop_and_next_title_do_not_create_history(tmp_path, routed, stop_outcome):
    from unittest.mock import AsyncMock, Mock

    config = make_config(tmp_path, "simkl-early-stop")
    config.SCROBBLE_MODE = "scrobble"
    config.SIMKL_CLIENT_ID = "simkl-client-fixture"
    config.SIMKL_API_URL = "https://simkl.example.test"
    provider_watches = []
    requests = []
    open_movie = False

    def provider(request: httpx.Request) -> httpx.Response:
        nonlocal open_movie
        path = request.url.path
        payload = json.loads(request.content)
        native_minimum = int(request.url.params.get("min_progress", "80"))
        requests.append((path, payload.get("progress"), native_minimum))
        action = "pause"
        if path == "/scrobble/start":
            # Model a previous item whose position has advanced during a failed close.
            if open_movie and 99 >= native_minimum:
                provider_watches.append("previous movie")
            open_movie = "movie" in payload
            action = "start"
        elif path == "/scrobble/stop":
            if stop_outcome == "rate_limited":
                return httpx.Response(429)
            if payload["progress"] >= native_minimum:
                provider_watches.append("stopped movie")
                action = "scrobble"
            open_movie = False
        elif path == "/sync/history":
            provider_watches.append("explicit history")
        else:
            pytest.fail(f"Unexpected Simkl request: {path}")
        return httpx.Response(200, json={"action": action})

    app = create_production_app(config, version="3.5.0", transport_factory=lambda: httpx.MockTransport(provider))
    runtime = app.state.runtime
    runtime.settings_mgr.set_server_enabled("jellyfin", True)
    runtime.settings_mgr.set_tracker_enabled("trakt", False)
    runtime.settings_mgr.set_tracker_enabled("simkl", True)
    runtime.settings_mgr.update_rules_settings({"movie_scrobble_threshold": 90, "scrobble_threshold": 80})
    runtime.simkl.save_tokens({"access_token": "simkl-access-fixture"})
    runtime.multi_tracker.anime_resolver.resolve = AsyncMock(return_value=None)
    if routed:
        runtime.automation_rules_mgr.evaluate = Mock(return_value={"decision": "route", "trackers": ["simkl"]})

    def jellyfin(event, item_type, offset, *, reported_completed=False):
        item = {"Id": f"fixture-{item_type}", "Type": item_type, "Name": f"Fixture {item_type}"}
        if item_type == "Episode":
            item.update({"SeriesName": "Fixture series", "ParentIndexNumber": 1, "IndexNumber": 2})
        return {
            "NotificationType": event,
            "PlayedToCompletion": reported_completed,
            "ServerId": "fixture-server",
            "UserId": "fixture-user",
            "NotificationUsername": "viewer",
            "PlaySessionId": f"fixture-{item_type}",
            "Item": item,
            "RunTimeTicks": 10_000_000_000,
            "PlaybackPositionTicks": offset,
        }

    try:
        async with make_async_test_client(app, headers={"x-webhook-secret": config.WEBHOOK_SECRET}) as client:
            start = await client.post("/webhook/jellyfin", json=jellyfin("PlaybackStart", "Movie", 0))
            assert start.json()["status"] == "success"
            await drain_runtime_tasks(runtime)
            stop = await client.post(
                "/webhook/jellyfin",
                json=jellyfin(
                    "PlaybackStop", "Movie", 8_500_000_000, reported_completed=stop_outcome == "reported_completed"
                ),
            )
            if stop_outcome == "reported_completed":
                assert stop.json()["status"] == "deferred"
            else:
                assert stop.json()["action"] == "playback_stopped"
            await drain_runtime_tasks(runtime)
            await client.post("/webhook/jellyfin", json=jellyfin("PlaybackStart", "Episode", 0))
            await drain_runtime_tasks(runtime)
        assert requests == [
            ("/scrobble/start", 0, 100),
            ("/scrobble/stop", 85, 100),
            ("/scrobble/start", 0, 100),
        ]
        assert provider_watches == []
    finally:
        await runtime.aclose()


def test_episode_activity_without_coordinates_keeps_reported_title(runtime):
    media = runtime.ParsedMedia(
        event="media.play",
        media_type="episode",
        title="Fixture episode",
        show_title="Fixture series",
        username="viewer",
    )

    runtime.log_event(media, "scrobble_start", {"status": "success"})

    assert runtime.recent_events[0]["title"] == "Fixture series - Fixture episode"
    assert runtime.recent_events[0]["media_payload"]["season"] is None
    assert runtime.recent_events[0]["media_payload"]["episode"] is None
