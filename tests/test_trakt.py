"""Focused tests migrated from the former test_scrobbler monolith."""

from unittest.mock import AsyncMock, patch

import httpx
import pytest

from app.clients.trakt_client import TraktClient
from app.plex_parser import parse_plex_webhook
from tests.helpers import (
    _ensure_servers_enabled_for_tests,  # noqa: F401
    make_async_test_client,
)

pytestmark = pytest.mark.usefixtures("_ensure_servers_enabled_for_tests")


def test_tv_show_year_extraction():
    payload = {
        "event": "media.scrobble",
        "Account": {"title": "selits"},
        "Metadata": {
            "type": "episode",
            "title": "Pilot",
            "grandparentTitle": "Doctor Who",
            "grandparentYear": 2005,
            "parentIndex": 1,
            "index": 1,
            "duration": 2700000,
            "viewOffset": 2700000,
        },
    }
    parsed = parse_plex_webhook(payload)
    assert parsed is not None
    assert parsed.show_year == 2005

    scrobble_data = parsed.to_trakt_scrobble_payload()
    assert scrobble_data["show"]["year"] == 2005

    history_data = parsed.to_trakt_history_payload()
    assert history_data["shows"][0]["year"] == 2005


@pytest.mark.asyncio
@pytest.mark.parametrize("method_name", ["scrobble_pause", "scrobble_stop"])
async def test_trakt_pause_and_stop_skip_progress_below_one_percent(runtime, method_name):
    client = TraktClient(
        runtime.Config, settings=runtime.settings_mgr, crypto=runtime.application_services.settings.crypto
    )
    with patch.object(client, "_post_authenticated", new_callable=AsyncMock) as mock_post:
        scrobble = getattr(client, method_name)
        skipped = await scrobble({"movie": {"title": "Test"}, "progress": 0.99})
        assert skipped["status"] == "skipped"
        mock_post.assert_not_awaited()

        mock_post.return_value = {"action": "pause"}
        result = await scrobble({"movie": {"title": "Test"}, "progress": 1.0})
        assert result == {"action": "pause"}
        mock_post.assert_awaited_once()


@pytest.mark.asyncio
async def test_trakt_client_401_retry(tmp_path, runtime):
    class FakeConfig:
        TRAKT_CLIENT_ID = "cid"
        TRAKT_CLIENT_SECRET = "csec"
        TRAKT_API_URL = "https://api.trakt.tv"
        TRAKT_TOKENS_FILE = tmp_path / "tokens.json"

    client = TraktClient(FakeConfig, settings=runtime.settings_mgr, crypto=runtime.application_services.settings.crypto)
    client.save_tokens(
        {
            "access_token": "expired_token",
            "refresh_token": "valid_refresh",
            "created_at": 9999999999,
            "expires_in": 7200,
        }
    )

    call_count = 0

    def mock_handler(request: httpx.Request):
        nonlocal call_count
        if request.url.path == "/oauth/token":
            return httpx.Response(
                200,
                json={
                    "access_token": "fresh_token",
                    "refresh_token": "new_refresh",
                    "expires_in": 7200,
                    "created_at": 200,
                },
            )
        elif request.url.path == "/scrobble/start":
            call_count += 1
            if request.headers.get("Authorization") == "Bearer expired_token":
                return httpx.Response(401, text="Unauthorized")
            elif request.headers.get("Authorization") == "Bearer fresh_token":
                return httpx.Response(201, json={"action": "start"})
        return httpx.Response(404)

    transport = httpx.MockTransport(mock_handler)
    client._http_client = httpx.AsyncClient(transport=transport)

    res = await client.scrobble_start({"movie": {"title": "Test"}})
    assert res == {"action": "start"}
    assert call_count == 2
    await client.close()


@pytest.mark.asyncio
async def test_trakt_collection_limit_response_is_redacted_and_classified(runtime, monkeypatch):
    async def handler(_request: httpx.Request):
        return httpx.Response(420, json={"error": "collection_limit_reached", "private_detail": "ignored"})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(runtime.trakt, "get_client", lambda: http)
    monkeypatch.setattr(runtime.trakt, "_get_headers", AsyncMock(return_value={}))

    result = await runtime.trakt.sync_collection({"movies": [{"title": "Fixture"}]})

    assert result == {
        "status": 420,
        "code": "collection_limit_reached",
        "error": "collection_limit_reached",
    }
    await http.aclose()


@pytest.mark.asyncio
async def test_trakt_http_400_log_names_operation_without_url_or_response_body(runtime, monkeypatch, caplog):
    private_body = "private-provider-error-body"

    async def handler(_request: httpx.Request):
        return httpx.Response(400, text=private_body)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(runtime.trakt, "get_client", lambda: http)
    monkeypatch.setattr(runtime.trakt, "_get_headers", AsyncMock(return_value={}))

    with caplog.at_level("WARNING", logger="trakt_client"):
        result = await runtime.trakt.scrobble_stop({"movie": {"title": "Fixture"}}, progress=50.0)

    assert result["status"] == 400
    assert "HTTP 400" in caplog.text and "scrobble_stop" in caplog.text
    assert "api.trakt.tv" not in caplog.text and private_body not in caplog.text
    await http.aclose()


@pytest.mark.asyncio
async def test_trakt_client_429_backoff(tmp_path, runtime):
    class FakeConfig:
        TRAKT_CLIENT_ID = "cid"
        TRAKT_CLIENT_SECRET = "csec"
        TRAKT_API_URL = "https://api.trakt.tv"
        TRAKT_TOKENS_FILE = tmp_path / "tokens.json"

    mock_sleep = AsyncMock()
    client = TraktClient(
        FakeConfig,
        settings=runtime.settings_mgr,
        crypto=runtime.application_services.settings.crypto,
        sleep=mock_sleep,
        transport_factory=lambda: httpx.MockTransport(mock_handler),
    )
    client.save_tokens({"access_token": "tok", "refresh_token": "ref", "created_at": 9999999999, "expires_in": 7200})

    call_count = 0

    def mock_handler(request: httpx.Request):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            return httpx.Response(429, headers={"Retry-After": "1"}, text="Rate limited")
        return httpx.Response(200, json={"action": "start"})

    res = await client.scrobble_start({"movie": {"title": "Test"}})
    assert res == {"action": "start"}
    assert call_count == 2
    mock_sleep.assert_awaited_once_with(1)
    await client.close()


def test_trakt_retry_after_and_exponential_fallback():
    from app.clients.trakt_client import _retry_delay

    assert _retry_delay("45", 0) == 45.0
    assert _retry_delay(None, 0) == 1.0
    assert _retry_delay(None, 2) == 4.0


@pytest.mark.asyncio
async def test_api_events_and_clear(runtime):
    client = make_async_test_client(runtime.app)
    # Get events
    res = await client.get("/api/events")
    assert res.status_code == 200
    assert "events" in res.json()

    # Clear events
    clear_res = await client.post("/api/events/clear")
    assert clear_res.status_code == 200
    assert clear_res.json()["status"] == "cleared"

    res_after = await client.get("/api/events")
    assert res_after.json()["events"] == []


@pytest.mark.asyncio
async def test_trakt_sync_ratings(tmp_path, runtime):
    class FakeConfig:
        TRAKT_CLIENT_ID = "cid"
        TRAKT_CLIENT_SECRET = "csec"
        TRAKT_API_URL = "https://api.trakt.tv"
        TRAKT_TOKENS_FILE = tmp_path / "tokens.json"

    client = TraktClient(FakeConfig, settings=runtime.settings_mgr, crypto=runtime.application_services.settings.crypto)
    client.save_tokens({"access_token": "valid_token", "created_at": 9999999999, "expires_in": 7200})

    def mock_handler(request: httpx.Request):
        if request.url.path == "/sync/ratings":
            return httpx.Response(201, json={"added": {"movies": 1}})
        return httpx.Response(404)

    transport = httpx.MockTransport(mock_handler)
    client._http_client = httpx.AsyncClient(transport=transport)

    res = await client.sync_ratings({"movies": [{"rating": 9, "title": "Test"}]})
    assert res == {"added": {"movies": 1}}
    await client.close()


@pytest.mark.asyncio
async def test_trakt_search_media(runtime):
    mock_client = AsyncMock()
    mock_client.get.return_value = httpx.Response(
        200,
        json=[
            {
                "type": "movie",
                "movie": {
                    "title": "Inception",
                    "year": 2010,
                    "ids": {"imdb": "tt1375666", "trakt": 16},
                },
            }
        ],
    )

    with (
        patch.object(runtime.trakt, "get_client", return_value=mock_client),
        patch.object(runtime.trakt, "_get_headers", new_callable=AsyncMock) as mock_headers,
    ):
        mock_headers.return_value = {"trakt-api-key": "fake"}
        results = await runtime.trakt.search_media("Inception", "movie")
        assert len(results) == 1
        assert results[0]["movie"]["title"] == "Inception"
