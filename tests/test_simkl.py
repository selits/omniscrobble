"""Focused tests migrated from the former test_scrobbler monolith."""

import asyncio
import json
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs

import httpx
import pytest

from app.plex_parser import ParsedMedia
from app.services.queue_manager import QUEUE_CLAIM_LEASE_SECONDS, QueueManager, QueueRestoreBusy, process_queue
from app.services.token_health_monitor import TokenHealthMonitor
from tests.helpers import (
    _ensure_servers_enabled_for_tests,  # noqa: F401
    dashboard_asset_text,
    drain_runtime_tasks,
    make_async_test_client,
)

pytestmark = pytest.mark.usefixtures("_ensure_servers_enabled_for_tests")


@pytest.mark.asyncio
async def test_simkl_proactive_refresh_and_overlapping_unauthorized_requests(runtime, monkeypatch):
    now = 1_700_000_000
    simkl = runtime.simkl
    monkeypatch.setattr(simkl, "_clock", lambda: now)
    monkeypatch.setattr(simkl, "client_id", "fixture-client")
    simkl.save_tokens(
        {
            "access_token": "fixture-old",
            "refresh_token": "fixture-refresh",
            "created_at": now - 3600,
            "expires_in": 7200,
        }
    )
    monitor = TokenHealthMonitor(runtime.Config, notifications=runtime.notifier, clock=lambda: now)
    read_started = asyncio.Event()
    release_read = asyncio.Event()
    release_refresh = asyncio.Event()
    write_rejected = asyncio.Event()
    refresh_started = asyncio.Event()
    exchanges = []
    authorized = []

    async def respond(request):
        path = request.url.path
        if path == "/oauth2/token":
            exchanges.append(parse_qs(request.content.decode())["refresh_token"])
            refresh_started.set()
            await release_refresh.wait()
            return httpx.Response(
                200,
                json={
                    "access_token": "fixture-new",
                    "refresh_token": "fixture-rotated",
                    "expires_in": 172800,
                },
            )
        if request.headers["Authorization"] == "Bearer fixture-old":
            if path == "/sync/activities":
                read_started.set()
                await release_read.wait()
            else:
                write_rejected.set()
            return httpx.Response(401)
        authorized.append((path, request.headers["Authorization"]))
        return httpx.Response(200, json={"ok": True})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr(simkl, "get_client", lambda: client)
        async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
            read = tasks.create_task(simkl.get_activities())
            await read_started.wait()
            health = tasks.create_task(monitor.evaluate_simkl(simkl))
            await refresh_started.wait()
            write = tasks.create_task(simkl.bulk_sync_history({"movies": []}))
            await write_rejected.wait()
            release_refresh.set()
            assert (await health)["days_remaining"] == 2
            release_read.set()
            assert await read == {"ok": True}
            assert (await write)["status"] == "success"
        assert await simkl.get_activities() == {"ok": True}

    assert exchanges == [["fixture-refresh"]]
    assert sorted(authorized) == [
        ("/sync/activities", "Bearer fixture-new"),
        ("/sync/activities", "Bearer fixture-new"),
        ("/sync/history", "Bearer fixture-new"),
    ]
    saved = simkl.crypto.read_secure_json(simkl.tokens_file)
    assert saved["access_token"] == "fixture-new"
    assert saved["refresh_token"] == "fixture-rotated"


@pytest.mark.asyncio
async def test_simkl_does_not_retry_rejected_write_after_account_changes(runtime, monkeypatch):
    simkl = runtime.simkl
    monkeypatch.setattr(simkl, "client_id", "fixture-client")
    simkl.save_tokens({"access_token": "fixture-old", "refresh_token": "fixture-refresh"})
    requests = []

    def respond(request):
        requests.append(request.url.path)
        if request.url.path == "/oauth2/token":
            simkl.save_tokens({"access_token": "fixture-relinked", "refresh_token": "fixture-relinked-refresh"})
            return httpx.Response(200, json={"access_token": "fixture-stale"})
        return httpx.Response(401)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr(simkl, "get_client", lambda: client)
        assert (await simkl.bulk_sync_history({"movies": []}))["code"] == 401

    assert requests == ["/sync/history", "/oauth2/token"]
    assert simkl.get_access_token() == "fixture-relinked"
    assert simkl.crypto.read_secure_json(simkl.tokens_file)["access_token"] == "fixture-relinked"


@pytest.mark.asyncio
async def test_simkl_playback_id_rejection_expires_and_leaves_history_independent(runtime, monkeypatch):
    now = 1_700_000_000.0
    monkeypatch.setattr(runtime.simkl, "_clock", lambda: now)
    monkeypatch.setattr(runtime.simkl, "access_token", "fixture-access")
    requests = []

    def respond(request):
        requests.append(request.url.path)
        if request.url.path == "/scrobble/start":
            return httpx.Response(404, json={"error": "id_err"})
        return httpx.Response(200, json={"added": {"movies": 1}})

    media = ParsedMedia(event="media.play", username="viewer", media_type="movie", title="Fixture film")
    media._plex_viewing_generation = "fixture-generation"
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr(runtime.simkl, "get_client", lambda: client)
        assert (await runtime.simkl.scrobble_start(media, 10))["reason"] == "id_err"
        assert (await runtime.simkl.scrobble_start(media, 10))["status"] == "skipped"
        assert (await runtime.simkl.sync_history(media))["status"] == "success"
        now += 300
        assert (await runtime.simkl.scrobble_start(media, 10))["reason"] == "id_err"

    assert requests == ["/scrobble/start", "/sync/history", "/scrobble/start"]


@pytest.mark.asyncio
async def test_simkl_id_rejection_after_refresh_belongs_to_credentials_that_received_it(runtime, monkeypatch):
    monkeypatch.setattr(runtime.simkl, "access_token", "fixture-old")
    monkeypatch.setattr(runtime.simkl, "refresh_token", "fixture-refresh")
    authorization = []

    async def refresh():
        runtime.simkl.access_token = "fixture-new"
        return True

    def respond(request):
        authorization.append(request.headers["authorization"])
        if len(authorization) == 1:
            return httpx.Response(401)
        return httpx.Response(404, json={"error": "id_err"})

    monkeypatch.setattr(runtime.simkl, "refresh_access_token", refresh)
    media = ParsedMedia(event="media.play", username="viewer", media_type="movie", title="Fixture film")
    media._plex_viewing_generation = "fixture-generation"
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr(runtime.simkl, "get_client", lambda: client)
        assert (await runtime.simkl.scrobble_start(media, 10))["reason"] == "id_err"
        assert (await runtime.simkl.scrobble_start(media, 10))["status"] == "skipped"

    assert authorization == ["Bearer fixture-old", "Bearer fixture-new"]


@pytest.mark.parametrize(
    "event,progress,native",
    [("media.scrobble", 95, False), ("media.stop", 95, True), ("media.pause", 95, True), ("media.stop", 75, False)],
)
@pytest.mark.parametrize("status", ["success", "error"])
@pytest.mark.asyncio
async def test_simkl_completion_uses_one_provider_operation(runtime, monkeypatch, event, progress, native, status):
    runtime.settings_mgr.set_tracker_enabled("simkl", True)
    runtime.settings_mgr.update_rules_settings({"movie_scrobble_threshold": 70})
    monkeypatch.setattr(runtime.simkl, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.simkl, "is_enabled", lambda: True)
    monkeypatch.setattr(runtime.notifier, "send_failure_alert", AsyncMock())
    media = ParsedMedia(event=event, username="viewer", media_type="movie", title="Fixture film", progress=progress)
    stop = AsyncMock(return_value={"status": status})
    history = AsyncMock(return_value={"status": status})
    monkeypatch.setattr(runtime.simkl, "scrobble_stop", stop)
    monkeypatch.setattr(runtime.simkl, "sync_history", history)

    result = await runtime.execute_simkl_scrobble(media, "scrobble_stop", event)

    assert result["status"] == ("success" if status == "success" else "failed")
    if native:
        stop.assert_awaited_once_with(media, progress=progress)
        history.assert_not_awaited()
    else:
        stop.assert_not_awaited()
        history.assert_awaited_once()
        assert history.call_args.args == (media,)
        assert history.call_args.kwargs["watched_at"]


@pytest.mark.parametrize(("retry_status", "queue_status"), [(429, "pending"), (503, "failed")])
@pytest.mark.asyncio
async def test_simkl_completion_uses_response_after_token_refresh(runtime, monkeypatch, retry_status, queue_status):
    runtime.settings_mgr.set_tracker_enabled("simkl", True)
    monkeypatch.setattr(runtime.simkl, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.simkl, "is_enabled", lambda: True)
    monkeypatch.setattr(runtime.simkl, "refresh_token", "fixture-refresh-token")
    refresh = AsyncMock(return_value=True)
    monkeypatch.setattr(runtime.simkl, "refresh_access_token", refresh)
    monkeypatch.setattr(runtime.notifier, "send_failure_alert", AsyncMock())
    responses = iter((401, retry_status))
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(next(responses))

    media = ParsedMedia(event="media.scrobble", username="viewer", media_type="movie", title="Fixture", progress=95)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr(runtime.simkl, "get_client", lambda: client)
        await runtime.execute_simkl_scrobble(media, "mark_watched", "media.scrobble")
    refresh.assert_awaited_once()
    assert [request.url.path for request in requests] == ["/sync/history", "/sync/history"]
    assert requests[0].content == requests[1].content
    (row,) = runtime.queue_mgr.list_inspectable_items("all", limit=10, offset=0)
    assert row["status"] == queue_status
    assert ("HTTP 429" if retry_status == 429 else "uncertain") in row["last_error"]


@pytest.mark.parametrize(
    ("routed", "event", "code", "raise_threshold"),
    [
        (False, "media.scrobble", 429, False),
        (True, "media.scrobble", 429, False),
        (False, "media.stop", 503, False),
        (True, "media.stop", 503, False),
        (True, "media.stop", 401, False),
        (False, "media.stop", 422, False),
        (False, "media.stop", 429, True),
    ],
)
@pytest.mark.asyncio
async def test_live_simkl_completion_retry_survives_queue_reopen_and_keeps_trakt_success(
    runtime, monkeypatch, offline_anime_resolution, tmp_path, routed, event, code, raise_threshold
):
    now = int(runtime.queue_mgr._clock())
    monkeypatch.setattr(runtime.queue_mgr, "_clock", lambda: now)
    monkeypatch.setattr(runtime.config, "PLEX_ALLOWED_USERS", ["fixture-viewer"])
    monkeypatch.setattr(runtime.simkl, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.simkl, "is_enabled", lambda: True)
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.user_mgr, "get_client", lambda _username: runtime.trakt)
    monkeypatch.setattr(runtime.notifier, "send_failure_alert", AsyncMock())
    runtime.settings_mgr.set_tracker_enabled("trakt", True)
    runtime.settings_mgr.set_tracker_enabled("simkl", True)
    if routed:
        monkeypatch.setattr(
            runtime.automation_rules_mgr,
            "evaluate",
            lambda _: {"decision": "route", "reason": "Fixture route", "trackers": ["trakt", "simkl"]},
        )

    async def send_trakt_stop(_payload, **_kwargs):
        nonlocal now
        # A routed Simkl reservation can exist before Trakt finishes sending.
        now += 1
        return {"action": "scrobble"}

    trakt_stop = AsyncMock(side_effect=send_trakt_stop)
    monkeypatch.setattr(runtime.trakt, "scrobble_stop", trakt_stop)

    checked_reservation = False

    async def post_with_queue_snapshot(*args, **kwargs):
        nonlocal checked_reservation
        if simkl_post.await_count > 1:
            return {"status": "success", "data": {"added": {"movies": 1}}}

        current = QueueManager(db_path=runtime.queue_mgr.db_path, clock=lambda: now)
        (reservation,) = current.list_inspectable_items("processing", limit=10, offset=0)
        assert current.claim_pending() == []
        assert reservation["event_type"] == ("simkl_scrobble_stop" if event == "media.stop" else "simkl_sync_history")
        if not routed:
            assert reservation["event_id"] is not None
        snapshot = current.backup_snapshot()
        with pytest.raises(QueueRestoreBusy):
            runtime.queue_mgr.restore_snapshot(snapshot)

        # Reopen a copy of the database as it stood during the first outbound call.
        # The lease runs from the claim, which can follow the reservation.
        recovery_time = now + QUEUE_CLAIM_LEASE_SECONDS - 1
        recovered = QueueManager(
            db_path=tmp_path / "interrupted-queue.db",
            clock=lambda: recovery_time,
        )
        recovered.restore_snapshot(snapshot)
        assert recovered.claim_pending() == []
        assert recovered.get_item(reservation["id"])["status"] == "processing"
        recovery_time += 1
        assert recovered.claim_pending() == []
        failed = recovered.get_item(reservation["id"])
        assert failed["status"] == "failed"
        assert "uncertain" in failed["last_error"].lower()
        assert recovered.retry_failed_item(failed["id"], failed["event_id"]) == "confirmation_required"
        checked_reservation = True
        return {"status": "error", "code": code}

    simkl_post = AsyncMock(side_effect=post_with_queue_snapshot)
    monkeypatch.setattr(runtime.simkl, "_post", simkl_post)
    payload = {
        "event": event,
        "user": True,
        "Account": {"id": 101, "title": "fixture-viewer"},
        "Server": {"uuid": "fixture-server"},
        "Player": {"uuid": "fixture-player", "title": "Fixture Player"},
        "Metadata": {
            "type": "movie",
            "ratingKey": "42",
            "title": "Fixture film",
            "duration": 1_000_000,
            "viewOffset": 940_000,
        },
        "unrelated": "do-not-persist-this-webhook-field",
    }
    async with make_async_test_client(runtime.app) as client:
        response = await client.post("/webhook", json=payload)
        expected_action = "mark_watched" if event == "media.scrobble" else "scrobble_stop"
        assert response.json()["action"] == expected_action
        await drain_runtime_tasks(runtime)
        duplicate = await client.post("/webhook", json=payload)
        assert duplicate.json()["status"] == "ignored"
        await drain_runtime_tasks(runtime)

    entry = next(item for item in runtime.recent_events if item["action"] == expected_action)
    first_state = "queued" if code == 429 else "failed"
    assert entry["tracker_delivery"] == {"trakt": "success", "simkl": first_state}
    assert runtime.queue_mgr.get_event_queue_state(entry["event_id"], "trakt", empty_state="empty") == "empty"
    trakt_stop.assert_awaited_once()
    simkl_post.assert_awaited_once()
    assert checked_reservation

    queue = QueueManager(db_path=runtime.queue_mgr.db_path, clock=lambda: now)
    rows = queue.list_inspectable_items("all", limit=10, offset=0)
    if code == 422:
        (row,) = rows
        assert row["event_type"] == ("simkl_scrobble_stop" if event == "media.stop" else "simkl_sync_history")
        assert row["status"] == "failed"
        return
    (row,) = rows
    assert row["event_type"] == ("simkl_scrobble_stop" if event == "media.stop" else "simkl_sync_history")
    assert row["event_id"] == entry["event_id"]
    assert row["status"] == ("pending" if code == 429 else "failed")
    assert row["payload"]["media"]["progress"] == 94.0
    assert "raw_payload" not in row["payload"]["media"]
    assert "do-not-persist" not in json.dumps(row["payload"])
    queue_args = {
        "user_mgr": runtime.user_mgr,
        "simkl_client": runtime.simkl,
        "settings_manager": runtime.settings_mgr,
        "eligibility_policy": runtime.multi_tracker.eligibility,
        "on_result": runtime.record_queue_delivery,
    }
    if code != 429:
        assert (await process_queue(runtime.trakt, queue, **queue_args))["processed"] == 0
        assert queue.retry_failed_item(row["id"], entry["event_id"]) == "confirmation_required"
        assert queue.retry_failed_item(row["id"], entry["event_id"], True) == "queued"
    if raise_threshold:
        runtime.settings_mgr.update_rules_settings({"movie_scrobble_threshold": 95})
        assert (await process_queue(runtime.trakt, queue, **queue_args))["failed"] == 1
        assert queue.get_item(row["id"])["status"] == "failed"
        assert entry["tracker_delivery"] == {"trakt": "success", "simkl": "failed"}
        simkl_post.assert_awaited_once()
        trakt_stop.assert_awaited_once()
        return
    assert (await process_queue(runtime.trakt, queue, **queue_args))["succeeded"] == 1
    assert queue.get_item(row["id"])["status"] == "completed"
    assert entry["tracker_delivery"] == {"trakt": "success", "simkl": "success"}
    assert simkl_post.await_count == 2
    assert simkl_post.await_args_list[0] == simkl_post.await_args_list[1]
    trakt_stop.assert_awaited_once()


@pytest.mark.asyncio
async def test_manual_scrobble_simkl_honors_tracker_pause(offline_anime_resolution, runtime):
    """Verify that paused Simkl skips automatic and explicitly selected manual delivery."""

    # 1. Pause Simkl in settings (as user does to prevent webhook double-scrobbles)
    orig_simkl_setting = runtime.settings_mgr.is_tracker_enabled("simkl")
    try:
        runtime.settings_mgr.set_tracker_enabled("simkl", False)
        assert runtime.settings_mgr.is_tracker_enabled("simkl") is False

        # 2. Verify incoming webhook would not trigger Simkl auto-sync
        parsed_webhook = ParsedMedia(
            event="media.scrobble",
            username="testuser",
            media_type="movie",
            title="Dune: Part Two",
            year=2024,
            progress=100.0,
        )
        with patch.object(runtime, "execute_simkl_scrobble", new_callable=AsyncMock) as mock_simkl_auto:
            await runtime.execute_multi_tracker_dispatch(parsed_webhook, "mark_watched", "media.scrobble", 100.0)
            mock_simkl_auto.assert_not_called()

        # 3. Verify that explicitly selecting Simkl still honors the pause.
        with (
            patch.object(runtime.simkl, "is_enabled", return_value=True),
            patch.object(runtime.simkl, "is_authenticated", return_value=True),
            patch.object(runtime.simkl, "sync_history", new_callable=AsyncMock) as mock_simkl_manual,
            patch.object(runtime.simkl, "scrobble_start", new_callable=AsyncMock) as mock_simkl_start,
        ):
            mock_simkl_manual.return_value = {"added": {"movies": 1}}
            mock_simkl_start.return_value = {"action": "start"}

            # A. Manual watched to Simkl
            res_manual = await runtime.multi_tracker.dispatch_manual_scrobble(
                media=parsed_webhook,
                trakt_client=runtime.trakt,
                selected_trackers=["simkl"],
            )
            assert "simkl" not in res_manual["synced_trackers"]
            mock_simkl_manual.assert_not_called()

            # B. Manual start to Simkl
            res_start = await runtime.multi_tracker.dispatch_scrobble(
                action="start",
                media=parsed_webhook,
                trakt_client=runtime.trakt,
                progress=1.0,
                selected_trackers=["simkl"],
            )
            assert "simkl" not in res_start["trackers"]
            mock_simkl_start.assert_not_called()

    finally:
        runtime.settings_mgr.set_tracker_enabled("simkl", orig_simkl_setting)


@pytest.mark.asyncio
async def test_simkl_client_token_lifecycle(tmp_path, runtime):
    """Verify Simkl token file persistence, loading, and deletion."""
    from app.clients.simkl_client import SimklClient

    test_tokens_file = tmp_path / "simkl_tokens.json"
    client = SimklClient(
        client_id="test_simkl_id",
        client_secret="test_simkl_secret",
        tokens_file=test_tokens_file,
        config=runtime.Config,
        settings=runtime.settings_mgr,
        crypto=runtime.application_services.settings.crypto,
    )

    assert client.is_authenticated() is False
    assert client.get_access_token() is None

    # Save tokens
    client.save_tokens({"access_token": "simkl_secret_token_123", "token_type": "Bearer"})
    assert test_tokens_file.exists()
    assert client.is_authenticated() is True
    assert client.get_access_token() == "simkl_secret_token_123"

    # Reload from disk in a fresh client
    client2 = SimklClient(
        client_id="test_simkl_id",
        tokens_file=test_tokens_file,
        config=runtime.Config,
        settings=runtime.settings_mgr,
        crypto=runtime.application_services.settings.crypto,
    )
    assert client2.is_authenticated() is True
    assert client2.get_access_token() == "simkl_secret_token_123"

    # Delete tokens
    client2.delete_tokens()
    assert not test_tokens_file.exists()
    assert client2.is_authenticated() is False
    await client.close()
    await client2.close()


def test_simkl_client_payload_builder(runtime):
    """Verify Simkl JSON payload formatting for movies and TV episodes."""
    from app.clients.simkl_client import SimklClient
    from app.plex_parser import ParsedMedia

    client = SimklClient(
        client_id="test_id",
        config=runtime.Config,
        settings=runtime.settings_mgr,
        crypto=runtime.application_services.settings.crypto,
    )

    # 1. Movie payload
    movie = ParsedMedia(
        raw_payload={},
        event="media.scrobble",
        media_type="movie",
        title="Dune: Part Two",
        year=2024,
        username="test_user",
        ids={"imdb": "tt15239678", "tmdb": "693134"},
    )
    m_payload = client.build_media_payload(movie)
    assert "movie" in m_payload
    assert m_payload["movie"]["title"] == "Dune: Part Two"
    assert m_payload["movie"]["year"] == 2024
    assert m_payload["movie"]["ids"]["imdb"] == "tt15239678"
    assert m_payload["movie"]["ids"]["tmdb"] == "693134"

    # 2. Episode payload
    ep = ParsedMedia(
        raw_payload={},
        event="media.scrobble",
        media_type="episode",
        title="Severance",
        show_title="Severance",
        season=1,
        episode=9,
        show_year=2022,
        username="test_user",
        ids={"tvdb": "371980", "imdb": "tt11280740"},
    )
    e_payload = client.build_media_payload(ep)
    assert "show" in e_payload
    assert e_payload["show"]["title"] == "Severance"
    assert e_payload["show"]["year"] == 2022
    assert e_payload["show"]["ids"]["tvdb"] == "371980"
    assert "episode" in e_payload
    assert e_payload["episode"]["season"] == 1
    assert e_payload["episode"]["number"] == 9


@pytest.mark.asyncio
async def test_simkl_client_device_pin_and_poll(tmp_path, runtime):
    """Verify Simkl OAuth Device PIN flow request and polling."""
    import httpx

    from app.clients.simkl_client import SimklClient

    tokens_file = tmp_path / "simkl_test_tokens.json"

    def mock_pin_handler(request: httpx.Request):
        if "oauth/pin" in str(request.url) and "DEMO-PIN" not in str(request.url):
            return httpx.Response(
                200,
                json={"user_code": "DEMO-PIN", "verification_url": "https://simkl.com/pin/DEMO-PIN", "expires_in": 900},
            )
        elif "oauth/pin/DEMO-PIN" in str(request.url):
            return httpx.Response(
                200,
                json={"result": "OK", "access_token": "simkl_access_abc"},
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(mock_pin_handler)
    mock_http = httpx.AsyncClient(transport=transport)

    client = SimklClient(
        client_id="test_client_id",
        tokens_file=tokens_file,
        client=mock_http,
        config=runtime.Config,
        settings=runtime.settings_mgr,
        crypto=runtime.application_services.settings.crypto,
    )
    pin_data = await client.get_device_pin()
    assert pin_data["user_code"] == "DEMO-PIN"
    assert "https://simkl.com/pin/DEMO-PIN" in pin_data["verification_url"]

    poll_data = await client.poll_device_pin("DEMO-PIN")
    assert poll_data["result"] == "OK"
    assert poll_data["access_token"] == "simkl_access_abc"
    assert client.is_authenticated() is True
    assert client.get_access_token() == "simkl_access_abc"
    await client.close()


@pytest.mark.asyncio
async def test_simkl_client_scrobble_actions(tmp_path, runtime):
    """Verify Simkl scrobble_start, scrobble_pause, and scrobble_stop."""
    import httpx

    from app.clients.simkl_client import SimklClient
    from app.plex_parser import ParsedMedia

    tokens_file = tmp_path / "simkl_tokens.json"
    client = SimklClient(
        client_id="test_id",
        tokens_file=tokens_file,
        config=runtime.Config,
        settings=runtime.settings_mgr,
        crypto=runtime.application_services.settings.crypto,
    )
    client.save_tokens({"access_token": "valid_token"})

    scrobble_requests = []

    def mock_scrobble_handler(request: httpx.Request):
        scrobble_requests.append(
            {
                "url": str(request.url),
                "headers": dict(request.headers),
                "body": json.loads(request.content.decode("utf-8")),
            }
        )
        return httpx.Response(200, json={"result": "ok"})

    transport = httpx.MockTransport(mock_scrobble_handler)
    client._client = httpx.AsyncClient(transport=transport)

    media = ParsedMedia(
        raw_payload={},
        event="media.play",
        media_type="movie",
        title="Gladiator II",
        year=2024,
        username="test_user",
        progress=10.0,
    )

    # 1. Start
    res1 = await client.scrobble_start(media, progress=10.0)
    assert res1.get("status") == "success"
    assert res1.get("data", {}).get("result") == "ok"
    assert "scrobble/start" in scrobble_requests[-1]["url"]

    # 2. Pause
    res2 = await client.scrobble_pause(media, progress=50.0)
    assert res2.get("status") == "success"
    assert res2.get("data", {}).get("result") == "ok"
    assert "scrobble/pause" in scrobble_requests[-1]["url"]

    # 3. Stop
    res3 = await client.scrobble_stop(media, progress=95.0)
    assert res3.get("status") == "success"
    assert res3.get("data", {}).get("result") == "ok"
    assert "scrobble/stop" in scrobble_requests[-1]["url"]

    await client.close()


@pytest.mark.asyncio
async def test_simkl_http_400_rating_failure_is_classified_without_body_or_endpoint(runtime, monkeypatch, caplog):
    from app.plex_parser import ParsedMedia

    private_body = "private-provider-error-body"

    async def handler(_request: httpx.Request):
        return httpx.Response(400, text=private_body)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = runtime.simkl
    monkeypatch.setattr(client, "is_authenticated", lambda: True)
    monkeypatch.setattr(client, "get_client", lambda: http)
    monkeypatch.setattr(client, "_get_headers", lambda auth=True: {})
    media = ParsedMedia(event="media.scrobble", media_type="movie", title="Fixture", username="viewer")

    with caplog.at_level("WARNING", logger="omniscrobble.simkl"):
        result = await client.sync_ratings(media, 8)

    assert result["code"] == 400
    observations = client.get_delivery_observations()
    assert observations[-1]["operation"] == "ratings_sync"
    assert observations[-1]["reason"] == "http_rejection"
    assert observations[-1]["http_status"] == 400
    assert "(400)" in caplog.text and "ratings_sync" in caplog.text
    assert "private-provider-error-body" not in caplog.text and "/sync/ratings" not in caplog.text
    await http.aclose()


@pytest.mark.asyncio
async def test_simkl_client_sync_history_and_ratings(tmp_path, runtime):
    """Verify Simkl sync_history and sync_ratings with ParsedMedia objects."""
    import httpx

    from app.clients.simkl_client import SimklClient
    from app.plex_parser import ParsedMedia

    tokens_file = tmp_path / "simkl_tokens.json"
    client = SimklClient(
        client_id="test_id",
        tokens_file=tokens_file,
        config=runtime.Config,
        settings=runtime.settings_mgr,
        crypto=runtime.application_services.settings.crypto,
    )
    client.save_tokens({"access_token": "valid_token"})

    posted_requests = []

    def mock_post_handler(request: httpx.Request):
        posted_requests.append(
            {
                "url": str(request.url),
                "body": json.loads(request.content.decode("utf-8")),
            }
        )
        return httpx.Response(200, json={"result": "ok"})

    transport = httpx.MockTransport(mock_post_handler)
    client._client = httpx.AsyncClient(transport=transport)

    # 1. Movie sync_history with ids dict
    movie_media = ParsedMedia(
        raw_payload={},
        event="manual.scrobble",
        media_type="movie",
        title="Digger",
        year=2026,
        username="selits",
        ids={"imdb": "tt1234567", "tmdb": 98765},
    )
    res_movie = await client.sync_history(movie_media)
    assert res_movie.get("status") == "success"
    assert "/sync/history" in posted_requests[-1]["url"]
    movies_payload = posted_requests[-1]["body"].get("movies", [])
    assert len(movies_payload) == 1
    assert movies_payload[0]["title"] == "Digger"
    assert movies_payload[0]["year"] == 2026
    assert movies_payload[0]["ids"] == {"imdb": "tt1234567", "tmdb": "98765"}

    # 2. Show / Episode sync_history
    ep_media = ParsedMedia(
        raw_payload={},
        event="manual.scrobble",
        media_type="episode",
        title="Pilot",
        show_title="Test Series",
        show_year=2025,
        season=1,
        episode=1,
        username="selits",
        ids={"tvdb": 55555},
    )
    res_ep = await client.sync_history(ep_media)
    assert res_ep.get("status") == "success"
    shows_payload = posted_requests[-1]["body"].get("shows", [])
    assert len(shows_payload) == 1
    assert shows_payload[0]["title"] == "Test Series"
    assert shows_payload[0]["year"] == 2025
    assert shows_payload[0]["ids"] == {"tvdb": "55555"}
    assert shows_payload[0]["seasons"][0]["number"] == 1
    assert shows_payload[0]["seasons"][0]["episodes"][0]["number"] == 1

    # 3. Movie sync_ratings
    res_rate_movie = await client.sync_ratings(movie_media, rating=9)
    assert res_rate_movie.get("status") == "success"
    assert "/sync/ratings" in posted_requests[-1]["url"]
    rate_movies = posted_requests[-1]["body"].get("movies", [])
    assert len(rate_movies) == 1
    assert rate_movies[0]["title"] == "Digger"
    assert rate_movies[0]["rating"] == 9

    # 4. Show sync_ratings
    res_rate_show = await client.sync_ratings(ep_media, rating=10)
    assert res_rate_show.get("status") == "success"
    rate_shows = posted_requests[-1]["body"].get("shows", [])
    assert len(rate_shows) == 1
    assert rate_shows[0]["title"] == "Test Series"
    assert rate_shows[0]["rating"] == 10

    await client.close()


@pytest.mark.asyncio
async def test_multi_tracker_manual_scrobble_simkl_live_dispatch(tmp_path, offline_anime_resolution, runtime):
    """Verify dispatch_manual_scrobble works end-to-end with Simkl without AttributeError."""
    from unittest.mock import AsyncMock

    import httpx

    from app.clients.simkl_client import SimklClient
    from app.clients.trakt_client import TraktClient
    from app.plex_parser import ParsedMedia
    from app.services.multi_tracker import MultiTrackerManager

    tokens_file = tmp_path / "simkl_tokens.json"
    simkl = SimklClient(
        client_id="test_id",
        tokens_file=tokens_file,
        config=runtime.Config,
        settings=runtime.settings_mgr,
        crypto=runtime.application_services.settings.crypto,
    )
    simkl.save_tokens({"access_token": "valid_token"})

    simkl_requests = []

    def mock_simkl_handler(request: httpx.Request):
        simkl_requests.append(
            {
                "url": str(request.url),
                "body": json.loads(request.content.decode("utf-8")),
            }
        )
        return httpx.Response(200, json={"result": "ok"})

    simkl._client = httpx.AsyncClient(transport=httpx.MockTransport(mock_simkl_handler))

    mock_trakt = AsyncMock(spec=TraktClient)
    mock_trakt.is_authenticated.return_value = True
    mock_trakt.sync_history.return_value = {"added": {"movies": 1}}

    mt_mgr = MultiTrackerManager(
        simkl_client=simkl, config=runtime.Config, settings=runtime.settings_mgr, notifier_service=runtime.notifier
    )

    media = ParsedMedia(
        raw_payload={},
        event="manual.scrobble",
        media_type="movie",
        title="Digger",
        year=2026,
        username="selits",
        ids={"imdb": "tt1234567"},
    )

    res = await mt_mgr.dispatch_manual_scrobble(
        media=media,
        trakt_client=mock_trakt,
        selected_trackers=["simkl"],
    )

    assert res["status"] == "success"
    assert "simkl" in res["synced_trackers"]
    assert "simkl" not in res["errors"]
    assert len(simkl_requests) == 1
    assert "/sync/history" in simkl_requests[0]["url"]
    assert simkl_requests[0]["body"]["movies"][0]["ids"]["imdb"] == "tt1234567"

    await simkl.close()


@pytest.mark.asyncio
async def test_simkl_api_endpoints_and_views(runtime):
    """Verify /api/simkl/status, /api/simkl/pin, /api/simkl/poll, and /auth/simkl routes."""
    client = make_async_test_client(runtime.app)

    # 1. Demo Status
    demo_resp = await client.get("/api/simkl/status?demo=true")
    assert demo_resp.status_code == 200
    d_data = demo_resp.json()
    assert d_data["enabled"] is True
    assert d_data["configured"] is True
    assert d_data["authenticated"] is True
    assert d_data["user"] == "demo_viewer"

    # 2. Live Status (public read)
    live_resp = await client.get("/api/simkl/status")
    assert live_resp.status_code == 200

    # 3. Auth Simkl page (Admin protected)
    if runtime.Config.WEBHOOK_SECRET:
        unauth_page = await client.get("/auth/simkl")
        assert unauth_page.status_code == 401

        auth_page = await client.get(f"/auth/simkl?token={runtime.Config.WEBHOOK_SECRET}")
        assert auth_page.status_code == 200
        assert "Simkl" in auth_page.text
        assert "Device PIN Authorization" in auth_page.text
    else:
        auth_page = await client.get("/auth/simkl")
        assert auth_page.status_code == 200
        assert "Simkl" in auth_page.text

    # 4. Disconnect Simkl route
    if runtime.Config.WEBHOOK_SECRET:
        unauth_disc = await client.post("/api/simkl/disconnect")
        assert unauth_disc.status_code == 401

        auth_disc = await client.post(f"/api/simkl/disconnect?token={runtime.Config.WEBHOOK_SECRET}")
        assert auth_disc.status_code == 200
        assert auth_disc.json()["status"] == "ok"
    else:
        auth_disc = await client.post("/api/simkl/disconnect")
        assert auth_disc.status_code == 200
        assert auth_disc.json()["status"] == "ok"

    # 5. Simkl PIN endpoint
    with patch.object(runtime.Config, "WEBHOOK_SECRET", "testsecret"):
        unauth_pin = await client.post("/api/simkl/pin")
        assert unauth_pin.status_code == 401

        with patch.object(runtime.simkl, "get_device_pin", return_value={"error": "SIMKL_CLIENT_ID not configured"}):
            err_pin = await client.post("/api/simkl/pin?token=testsecret")
            assert err_pin.status_code == 400
            assert "SIMKL_CLIENT_ID not configured" in err_pin.json()["detail"]

        with patch.object(
            runtime.simkl,
            "get_device_pin",
            return_value={
                "user_code": "ABCD-1234",
                "device_code": "dev_123",
                "verification_url": "https://simkl.com/pin?user_code=ABCD-1234",
            },
        ):
            ok_pin = await client.post("/api/simkl/pin?token=testsecret")
            assert ok_pin.status_code == 200
            assert ok_pin.json()["user_code"] == "ABCD-1234"
            assert ok_pin.json()["device_code"] == "dev_123"

        with patch.object(
            runtime.simkl,
            "poll_device_pin",
            return_value={
                "status": "success",
                "result": "OK",
                "access_token": "fixture-access",
                "refresh_token": "fixture-refresh",
                "user_name": "fixture-simkl-user",
            },
        ) as mock_poll:
            poll_resp = await client.post(
                "/api/simkl/poll?token=testsecret", json={"user_code": "ABCD-1234", "device_code": "dev_123"}
            )
            assert poll_resp.status_code == 200
            assert poll_resp.json() == {
                "status": "success",
                "result": "OK",
                "user_name": "fixture-simkl-user",
            }
            mock_poll.assert_called_once_with("ABCD-1234", device_code="dev_123")


@pytest.mark.asyncio
async def test_simkl_client_auth_v2_device_flow(tmp_path, runtime):
    """Verify Simkl AUTH V2 Device PIN request, polling, and token refresh."""
    import httpx

    from app.clients.simkl_client import SimklClient

    tokens_file = tmp_path / "simkl_v2_tokens.json"

    def mock_v2_handler(request: httpx.Request):
        url = str(request.url)
        if "oauth2/device" in url:
            assert request.method == "POST"
            return httpx.Response(
                200,
                json={
                    "device_code": "v2_device_xyz",
                    "user_code": "WXYZ-1234",
                    "verification_uri": "https://simkl.com/pin",
                    "verification_uri_complete": "https://simkl.com/pin?user_code=WXYZ-1234",
                    "expires_in": 900,
                    "interval": 5,
                },
            )
        elif "oauth2/token" in url:
            body = request.content.decode("utf-8")
            if "grant_type=urn%3Aietf%3Aparams%3Aoauth%3Agrant-type%3Adevice_code" in body:
                if "pending" in body:
                    return httpx.Response(400, json={"error": "authorization_pending"})
                if "unauth_test" in body:
                    return httpx.Response(
                        401, json={"error": "invalid_client", "error_description": "Missing client_secret"}
                    )
                if "with_secret" in body:
                    assert "client_secret=my_secret_123" in body
                return httpx.Response(
                    200,
                    json={
                        "access_token": "v2_access_token_123",
                        "token_type": "Bearer",
                        "expires_in": 604800,
                        "refresh_token": "v2_refresh_token_456",
                        "scope": "media:read media:write",
                    },
                )
            elif "grant_type=refresh_token" in body:
                if "client_secret" in body:
                    assert "client_secret=my_secret_123" in body
                return httpx.Response(
                    200,
                    json={
                        "access_token": "v2_access_token_refreshed",
                        "token_type": "Bearer",
                        "expires_in": 604800,
                        "refresh_token": "v2_refresh_token_456",
                    },
                )
        elif "users/settings" in url:
            return httpx.Response(200, json={"user": {"name": "simkl_user_test"}})
        return httpx.Response(404)

    transport = httpx.MockTransport(mock_v2_handler)
    mock_http = httpx.AsyncClient(transport=transport)

    client = SimklClient(
        client_id="test_v2_client_id",
        client_secret="my_secret_123",
        tokens_file=tokens_file,
        client=mock_http,
        config=runtime.Config,
        settings=runtime.settings_mgr,
        crypto=runtime.application_services.settings.crypto,
    )
    assert client.effective_client_secret == "my_secret_123"

    pin_data = await client.get_device_pin()
    assert pin_data["auth_version"] == "v2"
    assert pin_data["device_code"] == "v2_device_xyz"
    assert pin_data["user_code"] == "WXYZ-1234"
    assert "https://simkl.com/pin?user_code=WXYZ-1234" in pin_data["verification_url"]

    # Poll 401 without secret guidance test
    client_no_secret = SimklClient(
        client_id="test_v2_client_id",
        tokens_file=tmp_path / "nosec.json",
        client=mock_http,
        config=runtime.Config,
        settings=runtime.settings_mgr,
        crypto=runtime.application_services.settings.crypto,
    )
    assert client_no_secret.effective_client_secret == ""
    err_401_data = await client_no_secret.poll_device_pin("WXYZ-1234", device_code="unauth_test")
    assert err_401_data["status"] == "error"
    assert "Server apps & services" in err_401_data["error"]
    assert "Client Secret" in err_401_data["error"]

    # Poll pending
    pending_data = await client.poll_device_pin("WXYZ-1234", device_code="v2_device_xyz_pending")
    assert pending_data["status"] == "pending"

    # Poll success with client_secret passed
    success_data = await client.poll_device_pin("WXYZ-1234", device_code="with_secret")
    assert success_data["status"] == "success"
    assert client.access_token == "v2_access_token_123"
    assert client.refresh_token == "v2_refresh_token_456"
    assert client.user_name == "simkl_user_test"

    # Refresh token with client_secret passed
    refreshed = await client.refresh_access_token()
    assert refreshed is True
    assert client.access_token == "v2_access_token_refreshed"
    await client.close()
    await client_no_secret.close()


@pytest.mark.asyncio
async def test_dashboard_renders_simkl_card(runtime):
    """Verify that the dashboard template renders the Simkl Multi-Tracker card and modal."""
    client = make_async_test_client(runtime.app)
    resp = await client.get("/")
    assert resp.status_code == 200
    html = resp.text + await dashboard_asset_text(client)

    assert "Multi-Tracker Hub" in html
    assert "Cloud Synchronization" in html
    assert "simkl-modal" in html
    assert "openSimklModal" in html
    assert "disconnectSimkl" in html


@pytest.mark.asyncio
async def test_simkl_client_all_items_and_bulk_sync(tmp_path, runtime):
    """Verify SimklClient get_all_items, get_activities, bulk_sync_history, and bulk_sync_ratings."""
    from app.clients.simkl_client import SimklClient

    def handler(request: httpx.Request) -> httpx.Response:
        url_str = str(request.url)
        if "/sync/all-items/movies" in url_str:
            return httpx.Response(
                200,
                json={
                    "movies": [
                        {
                            "movie": {"title": "Inception", "year": 2010, "ids": {"imdb": "tt1375666"}},
                            "status": "completed",
                        }
                    ]
                },
            )
        elif "/sync/activities" in url_str:
            return httpx.Response(
                200, json={"all": "2026-09-28T12:00:00Z", "movies": {"completed": "2026-09-28T12:00:00Z"}}
            )
        elif "/sync/history" in url_str and request.method == "POST":
            return httpx.Response(200, json={"status": "success", "added": {"movies": 1}})
        elif "/sync/ratings" in url_str and request.method == "POST":
            return httpx.Response(200, json={"status": "success", "rated": {"movies": 1}})
        return httpx.Response(404, json={"error": "not found"})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as async_client:
        tokens_file = tmp_path / "simkl_tokens.json"
        client = SimklClient(
            client=async_client,
            tokens_file=tokens_file,
            client_id="test_client_id",
            config=runtime.Config,
            settings=runtime.settings_mgr,
            crypto=runtime.application_services.settings.crypto,
        )
        client.access_token = "valid_token"

        # 1. get_all_items
        items = await client.get_all_items("movies")
        assert "movies" in items
        assert items["movies"][0]["movie"]["title"] == "Inception"

        # 2. get_activities
        act = await client.get_activities()
        assert "all" in act

        # 3. bulk_sync_history
        hist_res = await client.bulk_sync_history({"movies": [{"title": "Dune", "year": 2021}]})
        assert hist_res.get("status") == "success"

        # 4. bulk_sync_ratings
        rate_res = await client.bulk_sync_ratings({"movies": [{"title": "Dune", "rating": 10}]})
        assert rate_res.get("status") == "success"


@pytest.mark.asyncio
async def test_simkl_library_snapshot_rejects_provider_errors(runtime, monkeypatch):
    monkeypatch.setattr(runtime.simkl, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.simkl, "_get", AsyncMock(return_value={"error": "rate_limited", "code": 429}))

    with pytest.raises(RuntimeError, match="complete library snapshot"):
        await runtime.simkl.get_all_items("movies")


@pytest.mark.asyncio
async def test_quick_scrobble_modal_defaults_and_simkl_button(runtime):
    """Verify that the quick scrobble modal only defaults to configured trackers and co-watch is unchecked."""
    client = make_async_test_client(runtime.app)

    # 1. Test live dashboard (unauthenticated trackers by default in mock env)
    resp = await client.get("/")
    assert resp.status_code == 200
    html = resp.text + await dashboard_asset_text(client)

    # Co-watch partner must be unchecked by default
    assert '<input type="checkbox" id="scrobble-cowatch-check">' in html
    assert '<input type="checkbox" id="scrobble-cowatch-check" checked>' not in html

    # Reset JS logic must be present in openManualScrobbleModal
    assert "cowatchChk.checked = false" in html
    assert "'scrobble-trk-trakt':" in html

    # 2. Test demo dashboard (all trackers active in demo)
    resp_demo = await client.get("/demo")
    assert resp_demo.status_code == 200
    demo_html = resp_demo.text

    # Co-watch partner must be unchecked by default even in demo
    assert '<input type="checkbox" id="scrobble-cowatch-check">' in demo_html
    assert '<input type="checkbox" id="scrobble-cowatch-check" checked>' not in demo_html

    # Configured trackers are checked in demo
    assert '<input type="checkbox" id="scrobble-trk-trakt" checked>' in demo_html
    assert '<input type="checkbox" id="scrobble-trk-simkl" checked>' in demo_html
    assert '<input type="checkbox" id="scrobble-trk-anilist" checked>' in demo_html
    assert '<input type="checkbox" id="scrobble-trk-mal" checked>' in demo_html

    # Simkl card renders Quick Scrobble button
    assert "🍿 Quick Scrobble" in demo_html
    assert 'onclick="openManualScrobbleModal()"' in demo_html
