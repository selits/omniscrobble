"""Public I/O dependencies must remain lazy, isolated and correctly owned."""

import asyncio
import inspect
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from app.application import create_production_app
from app.composition import build_services
from app.plex_parser import ParsedMedia
from app.services.queue_manager import process_queue
from tests.test_composition import owned_config


class RecordingTransport(httpx.AsyncBaseTransport):
    def __init__(self, handler=None):
        self.handler = handler or (lambda request: httpx.Response(200, json={"ok": True}))
        self.requests = []
        self.closed = False
        self.close_count = 0

    async def handle_async_request(self, request):
        assert not self.closed
        await request.aread()
        self.requests.append(request)
        return self.handler(request)

    async def aclose(self):
        self.closed = True
        self.close_count += 1


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["initial-auth", "401-refresh", "429-backoff"])
@pytest.mark.parametrize("change", ["none", "pause", "filter"])
async def test_trakt_rechecks_operation_before_post(runtime, monkeypatch, offline_anime_resolution, boundary, change):
    runtime.settings_mgr.set_tracker_enabled("trakt", True)
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    requests = []
    delays = []
    rejected = {"initial-auth": None, "401-refresh": 401, "429-backoff": 429}[boundary]

    def change_settings():
        if change == "pause":
            runtime.settings_mgr.set_tracker_enabled("trakt", False)
        elif change == "filter":
            runtime.settings_mgr.update_rules_settings({"ignore_libraries": ["Private"]})

    async def token():
        if not rejected:
            change_settings()
        return "fixture-access"

    async def refresh():
        change_settings()
        return {"access_token": "fixture-refreshed"}

    async def sleep(delay):
        delays.append(delay)
        change_settings()

    def response(request):
        requests.append(request)
        if len(requests) == 1 and rejected:
            return httpx.Response(rejected, headers={"Retry-After": "2"})
        return httpx.Response(201, json={"added": {"movies": 1}})

    monkeypatch.setattr(runtime.trakt, "get_valid_token", token)
    monkeypatch.setattr(runtime.trakt, "refresh_token", refresh)
    monkeypatch.setattr(runtime.trakt, "_sleep", sleep)
    media = ParsedMedia(
        event="manual.scrobble",
        username="viewer",
        media_type="movie",
        title="Retry fixture",
        library_section_title="Private",
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as client:
        monkeypatch.setattr(runtime.trakt, "get_client", lambda: client)
        result = await runtime.multi_tracker.dispatch_manual_scrobble(media, runtime.trakt, ["trakt"])
    if change == "none":
        assert len(requests) == (2 if rejected else 1)
        assert result["synced_trackers"] == ["trakt"]
        assert requests[0].content == requests[-1].content
    else:
        assert len(requests) == int(bool(rejected))
        assert result["synced_trackers"] == []
        if not rejected:
            assert result["skipped"]["trakt"]["send_blocked"] is True
        else:
            assert "trakt" in result["errors"]
            assert result["retryable_trackers"] == (["trakt"] if rejected == 429 else [])
            if rejected == 429:
                assert result["tracker_error_codes"]["trakt"] == 429
    assert delays == ([2.0] if rejected == 429 else [])


@pytest.mark.asyncio
@pytest.mark.parametrize("pause", [False, True])
async def test_simkl_rechecks_operation_after_refresh(runtime, monkeypatch, offline_anime_resolution, pause):
    runtime.settings_mgr.set_tracker_enabled("simkl", True)
    monkeypatch.setattr(runtime.simkl, "is_enabled", lambda: True)
    monkeypatch.setattr(runtime.simkl, "access_token", "fixture-access")
    monkeypatch.setattr(runtime.simkl, "refresh_token", "fixture-refresh")
    requests = []

    async def refresh():
        if pause:
            runtime.settings_mgr.set_tracker_enabled("simkl", False)
        return True

    def response(request):
        requests.append(request)
        return httpx.Response(401) if len(requests) == 1 else httpx.Response(200, json={"added": {"movies": 1}})

    monkeypatch.setattr(runtime.simkl, "refresh_access_token", refresh)
    media = ParsedMedia(
        event="manual.scrobble",
        username="viewer",
        media_type="movie",
        title="Refresh fixture",
        ids={"tmdb": 42},
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as client:
        monkeypatch.setattr(runtime.simkl, "get_client", lambda: client)
        result = await runtime.multi_tracker.dispatch_manual_scrobble(media, runtime.trakt, ["simkl"])
    assert len(requests) == (1 if pause else 2)
    assert result["synced_trackers"] == ([] if pause else ["simkl"])
    assert result["errors"] == ({"simkl": "unauthorized"} if pause else {})
    assert result["retryable_trackers"] == []


@pytest.mark.asyncio
async def test_queue_holds_history_when_policy_changes_during_initial_auth(runtime, monkeypatch):
    runtime.settings_mgr.set_tracker_enabled("trakt", True)
    media = ParsedMedia(
        event="media.scrobble", username="viewer", media_type="movie", title="Queued film", duration_ms=5_400_000
    )
    row_id = runtime.queue_mgr.enqueue("sync_history", media.to_trakt_history_payload(), eligibility_media=media)
    requests = []

    async def paused():
        runtime.settings_mgr.set_tracker_enabled("trakt", False)
        return "fixture-access"

    def response(request):
        requests.append(request)
        return httpx.Response(201, json={"added": {"movies": 1}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as client:
        monkeypatch.setattr(runtime.trakt, "get_client", lambda: client)
        monkeypatch.setattr(runtime.trakt, "get_valid_token", paused)
        policy = runtime.multi_tracker.eligibility
        first = await process_queue(runtime.trakt, runtime.queue_mgr, eligibility_policy=policy)
        assert first == {"processed": 0, "succeeded": 0, "failed": 0}
        row = runtime.queue_mgr.get_item(row_id)
        assert row["status"] == "pending" and row["retry_count"] == 0
        assert requests == []
        runtime.settings_mgr.set_tracker_enabled("trakt", True)
        monkeypatch.setattr(runtime.trakt, "get_valid_token", AsyncMock(return_value="fixture-access"))
        second = await process_queue(runtime.trakt, runtime.queue_mgr, eligibility_policy=policy)
    assert second["succeeded"] == 1
    assert len(requests) == 1


@pytest.mark.asyncio
async def test_cancelled_trakt_write_does_not_leave_operation_policy_in_task(runtime, monkeypatch):
    runtime.settings_mgr.set_tracker_enabled("trakt", True)
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    requests = []

    async def cancel():
        runtime.settings_mgr.set_tracker_enabled("trakt", False)
        raise asyncio.CancelledError

    def response(request):
        requests.append(request)
        return httpx.Response(201, json={"added": {"movies": 1}})

    media = ParsedMedia(event="manual.scrobble", username="viewer", media_type="movie", title="Cancelled film")
    async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as client:
        monkeypatch.setattr(runtime.trakt, "get_client", lambda: client)
        monkeypatch.setattr(runtime.trakt, "get_valid_token", cancel)
        with pytest.raises(asyncio.CancelledError):
            await runtime.multi_tracker.dispatch_manual_scrobble(media, runtime.trakt, ["trakt"])
        assert requests == []
        monkeypatch.setattr(runtime.trakt, "get_valid_token", AsyncMock(return_value="fixture-access"))
        assert (await runtime.trakt.sync_history(media.to_trakt_history_payload())) == {"added": {"movies": 1}}
    assert len(requests) == 1


CLIENT_PATHS = [
    "trakt",
    "simkl",
    "anilist",
    "mal",
    "kitsu",
    "tmdb",
    "serializd",
    "mdblist",
    "reverse_sync_mgr.plex",
    "reverse_sync_mgr.jellyfin",
    "reverse_sync_mgr.emby",
    "sonarr",
    "radarr",
    "arr_bridge.sonarr",
    "arr_bridge.radarr",
    "arr_bridge.overseerr",
    "notifier",
    "partner:trakt",
    "partner:simkl",
    "partner:anilist",
    "partner:mal",
]


def client_at(runtime, path):
    if path.startswith("partner:"):
        return runtime.user_mgr.get_tracker_client("partner", path.split(":")[1])
    value = runtime
    for part in path.split("."):
        value = getattr(value, part)
    return value


@pytest.mark.asyncio
@pytest.mark.parametrize("path", CLIENT_PATHS)
async def test_factory_reaches_each_owned_session_lazily_and_closes_once(tmp_path, path):
    created = []

    def factory():
        transport = RecordingTransport()
        created.append(transport)
        return transport

    owner = create_production_app(owned_config(tmp_path), version="3.5.0", transport_factory=factory).state.runtime
    try:
        assert created == []
        client = client_at(owner, path)
        assert created == []
        session = client.get_client()
        assert client.get_client() is session
        assert len(created) == 1
        assert (await session.get("https://transport.invalid/probe")).json() == {"ok": True}
        assert len(created[0].requests) == 1
        await owner.aclose()
        assert session.is_closed
        assert created[0].closed
        assert created[0].close_count == 1
    finally:
        await owner.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("complete", [False, True])
async def test_unused_construction_and_shutdown_never_invoke_transport_factory(tmp_path, complete):
    factory = Mock(side_effect=AssertionError("Transport factory used during construction"))
    if complete:
        owner = create_production_app(owned_config(tmp_path), version="3.5.0", transport_factory=factory).state.runtime
    else:
        owner = build_services(owned_config(tmp_path), transport_factory=factory)
    await owner.aclose()
    factory.assert_not_called()


BORROWED_TYPES = [
    ("trakt_client", "TraktClient"),
    ("simkl_client", "SimklClient"),
    ("anilist_client", "AniListClient"),
    ("mal_client", "MyAnimeListClient"),
    ("kitsu_client", "KitsuClient"),
    ("tmdb_client", "TMDbClient"),
    ("serializd_client", "SerializdClient"),
    ("mdblist_client", "MDBListClient"),
    ("sonarr_client", "SonarrClient"),
    ("radarr_client", "RadarrClient"),
    ("plex_api_client", "PlexApiClient"),
    ("jellyfin_api_client", "JellyfinApiClient"),
    ("emby_api_client", "EmbyApiClient"),
    ("overseerr_client", "OverseerrClient"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("module,name", BORROWED_TYPES)
async def test_borrowed_http_client_takes_precedence_and_stays_caller_owned(runtime, module, name):
    import importlib

    cls = getattr(importlib.import_module("app.clients." + module), name)
    factory = Mock(side_effect=AssertionError("Borrowed session used a factory"))
    transport = RecordingTransport()
    async with httpx.AsyncClient(transport=transport) as external:
        parameters = inspect.signature(cls).parameters
        kwargs = {"client": external, "transport_factory": factory}
        for argument, value in {
            "config": runtime.config,
            "settings": runtime.settings_mgr,
            "crypto": runtime.application_services.settings.crypto,
        }.items():
            if argument in parameters:
                kwargs[argument] = value
        client = cls(**kwargs)
        assert client.get_client() is external
        assert (await client.get_client().get("https://transport.invalid/borrowed")).status_code == 200
        await client.close()
        assert not external.is_closed
        assert not transport.closed
        factory.assert_not_called()
    assert transport.closed


@pytest.mark.asyncio
@pytest.mark.parametrize("module,name", BORROWED_TYPES[4:8])
async def test_direct_transport_is_lazy_and_its_session_is_owned(runtime, module, name):
    import importlib

    cls = getattr(importlib.import_module("app.clients." + module), name)
    transport = RecordingTransport()
    factory = Mock(side_effect=AssertionError("Explicit transport used a factory"))
    client = cls(config=runtime.config, transport=transport, transport_factory=factory)
    assert transport.requests == []
    try:
        assert (await client.get_client().get("https://transport.invalid/direct")).status_code == 200
    finally:
        await client.close()
    assert transport.closed
    assert transport.close_count == 1
    factory.assert_not_called()


@pytest.mark.asyncio
async def test_real_http_dispatch_uses_injected_retry_delay_and_token_refresh(tmp_path):
    requests = []
    delays = []
    attempts = 0

    def respond(request):
        nonlocal attempts
        requests.append(request)
        if request.url.path == "/users/settings":
            return httpx.Response(200, json={"user": {"username": "fixture"}})
        if request.url.path == "/oauth/token":
            return httpx.Response(
                200,
                json={"access_token": "new-fixture-token", "refresh_token": "new-refresh", "expires_in": 90 * 86400},
            )
        if request.url.path == "/sync/history":
            return httpx.Response(200, json={"added": {"movies": 1}})
        assert request.url.path == "/scrobble/stop"
        attempts += 1
        if attempts == 1:
            return httpx.Response(429, headers={"Retry-After": "7"})
        if attempts == 3:
            return httpx.Response(401)
        return httpx.Response(200, json={"action": "scrobble"})

    async def sleep(seconds):
        delays.append(seconds)

    transports = []

    def factory():
        transport = RecordingTransport(respond)
        transports.append(transport)
        return transport

    config = owned_config(tmp_path)
    config.TRAKT_CLIENT_ID = "fixture-client"
    config.TRAKT_CLIENT_SECRET = "fixture-client-secret"
    config.WEBHOOK_SECRET = "fixture-admin"
    config.SCROBBLE_MODE = "watched_only"
    config.ANIME_AUTO_DETECT = False
    owner = create_production_app(config, version="3.5.0", transport_factory=factory, sleep=sleep).state.runtime
    owner.trakt.save_tokens(
        {
            "access_token": "old-fixture-token",
            "refresh_token": "old-refresh",
            "created_at": int(owner.clock()),
            "expires_in": 90 * 86400,
        }
    )
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=owner.app),
            base_url="http://testserver",
            headers={"x-webhook-secret": "fixture-admin"},
        ) as client:
            for title in ["First Film", "Second Film"]:
                response = await client.post(
                    "/api/scrobble",
                    json={
                        "title": title,
                        "media_type": "movie",
                        "year": 2026,
                        "action": "scrobble",
                        "imdb_id": "tt1234567",
                    },
                )
                assert response.status_code == 200
                assert response.json()["status"] == "success"
        assert delays == [7]
        assert attempts == 4
        histories = [request for request in requests if request.url.path == "/scrobble/stop"]
        assert histories[0].headers["authorization"] == "Bearer old-fixture-token"
        assert histories[-1].headers["authorization"] == "Bearer new-fixture-token"
        assert len(transports) == 1
        assert owner.queue_mgr.get_pending_count() == 0
    finally:
        await owner.aclose()
    assert transports[0].closed


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [False, True])
async def test_startup_warmup_is_controllable_and_cancellable(tmp_path, monkeypatch, cancel):
    entered, release = asyncio.Event(), asyncio.Event()
    delays = []

    async def sleep(seconds):
        delays.append(seconds)
        entered.set()
        await release.wait()

    config = owned_config(tmp_path)
    config.PLEX_URL, config.PLEX_TOKEN = "https://media.invalid", "fixture-media-token"
    config.REVERSE_SYNC_ON_STARTUP = True
    owner = create_production_app(config, version="3.5.0", sleep=sleep).state.runtime
    owner.trakt.save_tokens({"access_token": "startup-fixture-token"})
    scan = AsyncMock(return_value=[{"id": "fixture-item"}])
    reconcile = AsyncMock()
    monkeypatch.setattr(owner.reverse_sync_mgr, "scan_discrepancies", scan)
    monkeypatch.setattr(owner.reverse_sync_mgr, "execute_reconciliation", reconcile)
    task = owner.create_task(owner.reverse_sync_mgr.run_startup_sync())
    try:
        await asyncio.wait_for(entered.wait(), 5)
        assert delays == [15]
        scan.assert_not_awaited()
        if cancel:
            await owner.aclose()
            assert task.cancelled()
            scan.assert_not_awaited()
        else:
            release.set()
            await task
            scan.assert_awaited_once()
            reconcile.assert_awaited_once_with(direction="trakt_to_server")
    finally:
        await owner.aclose()


@pytest.mark.asyncio
async def test_temporary_connection_client_uses_graph_transport_and_closes_it(tmp_path):
    created = []

    def factory():
        transport = RecordingTransport(lambda request: httpx.Response(200, json={"version": "4.0"}))
        created.append(transport)
        return transport

    graph = build_services(owned_config(tmp_path), transport_factory=factory)
    owner = create_production_app(graph.settings.config, graph, version="3.5.0").state.runtime
    try:
        result = await owner.reverse_sync_mgr.test_connection(
            server="emby", url="https://media.invalid", token="fixture-token"
        )
        assert result["status"] == "connected"
        assert len(created) == 1
        assert created[0].closed
        assert created[0].close_count == 1
        client = owner.acquisition_handlers.sonarr_client(base_url="https://acquisition.invalid", api_key="fixture-key")
        try:
            assert (await client.get_client().get("https://acquisition.invalid/probe")).status_code == 200
        finally:
            await client.close()
        assert len(created) == 2 and created[1].closed
    finally:
        await owner.aclose()


@pytest.mark.asyncio
async def test_worker_sleep_dependency_preserves_shutdown_cancellation(tmp_path):
    entered = asyncio.Event()
    delays = []
    cancelled = []

    async def sleep(seconds):
        delays.append(seconds)
        entered.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.append(seconds)
            raise

    owner = create_production_app(owned_config(tmp_path), version="3.5.0", sleep=sleep).state.runtime
    try:
        async with owner.app.router.lifespan_context(owner.app):
            await asyncio.wait_for(entered.wait(), 5)
            workers = list(owner.application_services.worker_tasks.values())
            blocked = [task for task in workers if not task.done()]
            assert blocked and delays
        assert all(task.done() for task in workers)
        assert all(task.cancelled() or task.exception() is None for task in workers)
        assert sorted(cancelled) == sorted(delays)
    finally:
        await owner.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["signal", "timeout", "cancel", "error"])
async def test_configuration_wait_drains_both_tasks_for_every_outcome(outcome):
    from app.clocks import wait_for_event

    before = asyncio.all_tasks()
    signal, entered, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    error = RuntimeError("injected delay failed")

    async def sleep(seconds):
        assert seconds == 30
        entered.set()
        await release.wait()
        if outcome == "error":
            raise error

    task = asyncio.create_task(wait_for_event(signal, 30, sleep))
    await asyncio.wait_for(entered.wait(), 5)
    if outcome == "signal":
        signal.set()
        assert await task is True
    elif outcome == "timeout":
        release.set()
        assert await task is False
    elif outcome == "error":
        release.set()
        with pytest.raises(RuntimeError) as caught:
            await task
        assert caught.value is error
    else:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert asyncio.all_tasks() == before


@pytest.mark.asyncio
async def test_factory_error_propagates_on_first_use_and_later_use_can_retry(tmp_path):
    error = RuntimeError("transport setup failed")
    transport = RecordingTransport()
    factory = Mock(side_effect=[error, transport])
    owner = create_production_app(owned_config(tmp_path), version="3.5.0", transport_factory=factory).state.runtime
    try:
        factory.assert_not_called()
        with pytest.raises(RuntimeError) as caught:
            owner.trakt.get_client()
        assert caught.value is error
        assert (await owner.trakt.get_client().get("https://transport.invalid/retry")).status_code == 200
        assert factory.call_count == 2
    finally:
        await owner.aclose()
    assert transport.closed
