"""HTTP ingestion characterization independent of the production controller."""

import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI

from app.metrics import MetricsRegistry
from app.routes.ingestion import IngestionHandlers
from app.services.settings_manager import SettingsManager
from app.services.webhook_debugger import WebhookDebugger
from tests.test_composition import owned_config

PATHS = [("plex", "/webhook"), ("jellyfin", "/webhook/jellyfin"), ("emby", "/webhook/emby")]


def server_payload(server, username="casey", library="Films"):
    if server == "plex":
        return {
            "event": "media.play",
            "Account": {"title": username},
            "Metadata": {
                "type": "movie",
                "title": "Sample film",
                "librarySectionTitle": library,
                "duration": 1_000_000,
                "viewOffset": 100_000,
                "Guid": [{"id": "imdb://tt1234567"}, {"id": "tmdb://42"}],
            },
        }
    item = {
        "Type": "Movie",
        "Name": "Sample film",
        "LibraryName": library,
        "RunTimeTicks": 10_000_000_000,
        "ProviderIds": {"Imdb": "tt1234567", "Tmdb": "42"},
    }
    if server == "jellyfin":
        return {
            "NotificationType": "PlaybackStart",
            "NotificationUsername": username,
            "PlaybackPositionTicks": 1_000_000_000,
            "Item": item,
        }
    return {
        "Event": "playback.start",
        "User": {"Name": username},
        "Item": item,
        "PlaybackInfo": {"PositionTicks": 1_000_000_000},
    }


@pytest_asyncio.fixture
async def ingestion(tmp_path):
    config = owned_config(tmp_path)
    config.WEBHOOK_SECRET = "ingestion-test-secret"
    config.PLEX_ALLOWED_USERS = ["casey"]
    config.ALLOWED_LIBRARIES = []
    config.EXCLUDED_LIBRARIES = []
    settings = SettingsManager(config)
    for server in ("plex", "jellyfin", "emby"):
        settings.set_server_enabled(server, False)
    process = AsyncMock(return_value={"status": "success", "event_id": "event-identity"})
    debugger = WebhookDebugger(clock=lambda: 1_700_000_000.0)
    handlers = IngestionHandlers(
        config=config,
        settings_mgr=settings,
        metrics_registry=MetricsRegistry(),
        webhook_debugger=debugger,
        logger=logging.getLogger("ingestion-test"),
        process_media_event=process,
    )
    app = FastAPI()
    for path, handler in [
        ("/webhook", handlers.plex_webhook),
        ("/jellyfin", handlers.jellyfin_webhook),
        ("/webhook/jellyfin", handlers.jellyfin_webhook),
        ("/emby", handlers.emby_webhook),
        ("/webhook/emby", handlers.emby_webhook),
        ("/api/scrobble", handlers.standalone_scrobble_endpoint),
    ]:
        app.post(path)(handler)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://testserver", headers={"x-webhook-secret": config.WEBHOOK_SECRET}
    ) as client:
        yield SimpleNamespace(config=config, settings=settings, process=process, debugger=debugger, client=client)


@pytest.mark.parametrize("server,path", PATHS + [("jellyfin", "/jellyfin"), ("emby", "/emby")])
@pytest.mark.asyncio
async def test_server_parsers_normalize_native_shapes_and_keep_canonical_inspector_identity(ingestion, server, path):
    h = ingestion
    h.settings.set_server_enabled(server, True)
    result = await h.client.post(path, json=server_payload(server))
    assert result.json() == {"status": "success", "event_id": "event-identity"}
    parsed = h.process.call_args.args[0]
    assert (parsed.event, parsed.server_type, parsed.title, parsed.username) == (
        "media.play",
        server,
        "Sample film",
        "casey",
    )
    assert parsed.progress == 10.0 and parsed.duration_ms == 1_000_000 and parsed.view_offset_ms == 100_000
    assert parsed.ids == {"imdb": "tt1234567", "tmdb": 42}
    entry = h.debugger.get_history()[0]
    assert (entry["source"], entry["status"], entry["reason"]) == (server, "processed", "success")
    assert entry["endpoint"] == ("/webhook" if server == "plex" else f"/webhook/{server}")
    assert entry["headers"]["x-webhook-secret"] == "[REDACTED]"


@pytest.mark.parametrize("server,path", PATHS)
@pytest.mark.asyncio
async def test_secret_check_precedes_paused_listener_and_body_decoding(ingestion, server, path):
    h = ingestion
    result = await h.client.post(path, content="{", headers={"x-webhook-secret": "wrong"})
    assert result.status_code == 401
    assert h.debugger.get_auth_rejection_summary()["count"] == 1
    assert not h.debugger.get_history()
    h.process.assert_not_awaited()
    # A valid secret reaches the fast disabled-listener bypass without decoding.
    paused = await h.client.post(path, content="{", headers={"content-type": "application/json"})
    assert paused.json() == {"status": "ignored", "reason": f"{server.capitalize()} ingestion is paused in settings"}
    assert not h.debugger.get_history()


@pytest.mark.parametrize("encoding", ["json", "payload", "data", "upload", "raw"])
@pytest.mark.asyncio
async def test_existing_payload_encodings_reach_the_same_normalized_processor(ingestion, encoding):
    h = ingestion
    h.settings.set_server_enabled("plex", True)
    payload = server_payload("plex")
    if encoding == "json":
        response = await h.client.post("/webhook", json=payload)
    elif encoding in {"payload", "data"}:
        response = await h.client.post("/webhook", data={encoding: json.dumps(payload)})
    elif encoding == "upload":
        response = await h.client.post("/webhook", files={"payload": ("payload.json", json.dumps(payload))})
    else:
        response = await h.client.post("/webhook", content=json.dumps(payload), headers={"content-type": "text/plain"})
    assert response.status_code == 200 and response.json()["status"] == "success"
    assert h.process.call_args.args[0].ids["imdb"] == "tt1234567"


@pytest.mark.parametrize("server,path", PATHS)
@pytest.mark.asyncio
async def test_bad_json_returns_existing_error_before_payload_capture(ingestion, server, path):
    h = ingestion
    h.settings.set_server_enabled(server, True)
    response = await h.client.post(path, content="{", headers={"content-type": "application/json"})
    assert response.status_code == 400 and response.json()["detail"] == "Invalid JSON body"
    assert not h.debugger.get_history()
    h.process.assert_not_awaited()


@pytest.mark.parametrize("server,path", PATHS)
@pytest.mark.asyncio
async def test_json_recursion_error_returns_existing_error_before_payload_capture(ingestion, server, path, monkeypatch):
    h = ingestion
    h.settings.set_server_enabled(server, True)

    async def fail_json(_request):
        raise RecursionError("fixture nested JSON")

    monkeypatch.setattr("starlette.requests.Request.json", fail_json)
    response = await h.client.post(path, json={"event": "media.play"})
    assert response.status_code == 400
    assert response.json()["detail"] == "Invalid JSON body"
    assert not h.debugger.get_history()
    h.process.assert_not_awaited()


@pytest.mark.parametrize("server,path", PATHS)
@pytest.mark.asyncio
async def test_nonobject_json_is_ignored_by_native_parser_and_inspector_records_raw_shape(ingestion, server, path):
    h = ingestion
    h.settings.set_server_enabled(server, True)
    response = await h.client.post(path, json=[1])
    assert response.json()["status"] == "ignored"
    entry = h.debugger.get_history()[0]
    assert entry["status"] == "ignored" and entry["payload"] == {"raw": "[1]"}
    h.process.assert_not_awaited()


@pytest.mark.parametrize("server,path", PATHS)
@pytest.mark.asyncio
async def test_user_allowlist_keeps_server_specific_case_matching(ingestion, server, path):
    h = ingestion
    h.settings.set_server_enabled(server, True)
    response = await h.client.post(path, json=server_payload(server, username="CASEY"))
    assert response.json()["status"] == ("ignored" if server == "plex" else "success")
    if server == "plex":
        h.process.assert_not_awaited()
    else:
        assert h.process.call_args.args[0].username == "CASEY"


@pytest.mark.parametrize("server,path", PATHS)
@pytest.mark.parametrize("library", ["Static", "Dynamic"])
@pytest.mark.asyncio
async def test_static_and_dynamic_library_exclusions_remain_before_dispatch(
    ingestion, monkeypatch, server, path, library
):
    h = ingestion
    h.settings.set_server_enabled(server, True)
    h.config.EXCLUDED_LIBRARIES = ["Static"]
    monkeypatch.setattr(h.settings, "get_rules_settings", lambda: {"ignore_libraries": ["Dynamic", "Static"]})
    response = await h.client.post(path, json=server_payload(server, library=library))
    assert response.json()["status"] == "ignored"
    assert h.debugger.get_history()[0]["status"] == "ignored"
    assert h.config.EXCLUDED_LIBRARIES == ["Static"]
    h.process.assert_not_awaited()


@pytest.mark.parametrize("server,path", PATHS)
@pytest.mark.asyncio
async def test_dispatch_exception_updates_inspector_then_preserves_the_failure(ingestion, server, path):
    h = ingestion
    h.settings.set_server_enabled(server, True)
    original = RuntimeError("processor failed")
    h.process.side_effect = original
    with pytest.raises(RuntimeError) as caught:
        await h.client.post(path, json=server_payload(server))
    assert caught.value is original
    entry = h.debugger.get_history()[0]
    assert (entry["status"], entry["reason"]) == ("error", "processor failed")


@pytest.mark.parametrize(
    "action,event",
    [
        (" START ", "media.play"),
        ("resume", "media.play"),
        ("finish", "media.scrobble"),
        ("watched", "media.scrobble"),
        ("complete", "media.scrobble"),
        ("rating", "media.rate"),
        ("unknown", "media.unknown"),
    ],
)
@pytest.mark.asyncio
async def test_direct_action_aliases_and_user_identity_keep_existing_contract(ingestion, action, event):
    h = ingestion
    response = await h.client.post("/api/scrobble", json={"title": "Sample film", "action": action, "user": "other"})
    assert response.json()["status"] == "success"
    parsed = h.process.call_args.args[0]
    assert parsed.event == event and parsed.username == "other"
    assert parsed.server_type == "plex"  # Existing direct bridge default, not a new server identity.
    assert h.process.call_args.kwargs == {"endpoint_name": "api_scrobble"}


@pytest.mark.asyncio
async def test_direct_episode_fallback_id_cleanup_and_default_user_remain_compatible(ingestion):
    h = ingestion
    response = await h.client.post(
        "/api/scrobble",
        json={
            "title": "A series",
            "episode_title": "Pilot",
            "media_type": "episode",
            "season": 1,
            "episode": 2,
            "ids": {" IMDB ": " tt1234567 ", "TMDB": 42, "empty": None},
            "player": "Player",
        },
    )
    assert response.status_code == 200
    parsed = h.process.call_args.args[0]
    assert (parsed.title, parsed.show_title, parsed.username, parsed.device) == ("Pilot", "A series", "casey", "Player")
    assert parsed.ids == {"imdb": "tt1234567", "tmdb": "42"}
    assert h.debugger.get_history()[0]["source"] == "player"


@pytest.mark.asyncio
async def test_query_token_precedence_matches_existing_header_fallback(ingestion):
    h = ingestion
    h.settings.set_server_enabled("plex", True)
    rejected = await h.client.post("/webhook?token=wrong", json=server_payload("plex"))
    assert rejected.status_code == 401
    accepted = await h.client.post(
        "/webhook?token=ingestion-test-secret", json=server_payload("plex"), headers={"x-webhook-secret": "wrong"}
    )
    assert accepted.status_code == 200 and accepted.json()["status"] == "success"
    h.process.assert_awaited_once()
