"""Unit and integration tests for Plan 07: Custom Trakt Lists & Simkl Watchlist Content Bridge."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from app.clients.simkl_client import SimklClient
from app.clients.trakt_client import TraktClient
from app.services.arr_bridge import ArrBridgeManager
from app.services.list_sources import (
    ListSourceError,
    fetch_mdblist_json,
    normalize_list_source,
    validate_mdblist_url,
)
from tests.helpers import make_async_test_client


def test_validate_mdblist_url_and_source_normalization() -> None:
    assert validate_mdblist_url("https://mdblist.com/lists/alice/favorites/json", resolve_dns=False).startswith(
        "https://mdblist.com/"
    )
    for bad_url in (
        "http://mdblist.com/lists/alice/json",
        "https://localhost/list.json",
        "https://127.0.0.1/list.json",
        "https://10.0.0.1/list.json",
        "https://192.168.1.10/list.json",
        "https://internal.local/list.json",
        "https://user:pass@mdblist.com/list.json",
    ):
        with pytest.raises(ListSourceError):
            validate_mdblist_url(bad_url, resolve_dns=False)

    src = normalize_list_source(
        {
            "source_type": "trakt_list",
            "name": "Sci-Fi Picks",
            "list_slug": "sci-fi-picks",
            "username": "alice",
            "tags": [1, "2", 2],
            "quality_profile_id": 4,
            "root_folder": "/media/movies",
        },
        resolve_dns=False,
    )
    assert src["tags"] == [1, 2]
    assert src["quality_profile_id"] == 4
    assert src["root_folder"] == "/media/movies"

    with pytest.raises(ListSourceError):
        normalize_list_source({"source_type": "trakt_list", "name": "Bad", "list_slug": "../etc"}, resolve_dns=False)


@pytest.mark.asyncio
async def test_fetch_mdblist_json_guards_redirects_size_and_parses() -> None:
    def handler_ok(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=[
                {"title": "Arrival", "release_year": 2016, "mediatype": "movie", "imdb_id": "tt2543164", "id": 329865},
                {"title": "Severance", "year": 2022, "mediatype": "show", "tvdb_id": 371980},
            ],
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler_ok)) as client:
        items = await fetch_mdblist_json(
            "https://mdblist.com/lists/demo/json",
            client=client,
            resolve_dns=False,
        )
    assert len(items) == 2
    assert items[0]["media_type"] == "movie"
    assert items[0]["ids"] == {"imdb": "tt2543164", "tmdb": 329865}
    assert items[1]["media_type"] == "show"
    assert items[1]["ids"] == {"tvdb": 371980}

    def handler_redirect(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "https://evil.example.test/x"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler_redirect)) as client:
        with pytest.raises(ListSourceError, match="redirects"):
            await fetch_mdblist_json("https://mdblist.com/lists/demo/json", client=client, resolve_dns=False)

    def handler_big(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"x" * 2048)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler_big)) as client:
        with pytest.raises(ListSourceError, match="maximum allowed size"):
            await fetch_mdblist_json(
                "https://mdblist.com/lists/demo/json",
                client=client,
                max_bytes=512,
                resolve_dns=False,
            )


@pytest.mark.asyncio
async def test_trakt_and_simkl_list_fetchers() -> None:
    trakt = TraktClient()
    trakt._get_authenticated = AsyncMock(return_value=[{"name": "Sci-Fi", "ids": {"slug": "sci-fi"}}])  # type: ignore[method-assign]
    lists = await trakt.get_user_lists()
    assert len(lists) == 1
    trakt._get_authenticated = AsyncMock(return_value=[{"movie": {"title": "Dune"}}])  # type: ignore[method-assign]
    items = await trakt.get_list_items("sci-fi", "movies", username="alice")
    assert len(items) == 1
    with pytest.raises(ValueError):
        await trakt.get_list_items("../bad", "movies")

    simkl = SimklClient()
    simkl.is_authenticated = lambda: True  # type: ignore[method-assign]
    simkl._get = AsyncMock(  # type: ignore[method-assign]
        return_value={
            "movies": [
                {"status": "plantowatch", "movie": {"title": "Dune: Part Two"}},
                {"status": "completed", "movie": {"title": "Old Movie"}},
            ]
        }
    )
    ptw = await simkl.get_watchlist("movies")
    assert [row["movie"]["title"] for row in ptw] == ["Dune: Part Two"]


@pytest.mark.asyncio
async def test_arr_bridge_simkl_only_multi_source_and_dedup() -> None:
    settings = MagicMock()
    settings.is_overseerr_enabled.return_value = False
    settings.get_arr_settings.return_value = {}
    settings.get_arr_list_sources.return_value = [
        {
            "id": "simkl-ptw",
            "source_type": "simkl_watchlist",
            "name": "Simkl PTW",
            "enabled": True,
            "root_folder": "/movies-ptw",
            "quality_profile_id": 7,
            "tags": [3, 9],
        },
        {
            "id": "simkl-ptw-dup",
            "source_type": "simkl_watchlist",
            "name": "Simkl PTW Dup",
            "enabled": True,
        },
    ]

    trakt = MagicMock()
    trakt.is_authenticated.return_value = False
    simkl = MagicMock()
    simkl.is_authenticated.return_value = True
    simkl.get_watchlist = AsyncMock(
        side_effect=lambda kind: (
            [{"movie": {"title": "Arrival", "year": 2016, "ids": {"tmdb": 329865}}}]
            if kind == "movies"
            else ([{"anime": {"title": "Frieren", "year": 2023, "ids": {"tvdb": 424759}}}] if kind == "anime" else [])
        )
    )

    radarr = MagicMock()
    radarr.is_configured = True
    radarr.has_movie = AsyncMock(return_value=False)
    radarr.lookup_movie = AsyncMock(return_value=[{"title": "Arrival", "tmdbId": 329865}])
    radarr.add_movie = AsyncMock(return_value={"success": True})

    sonarr = MagicMock()
    sonarr.is_configured = True
    sonarr.has_series = AsyncMock(return_value=False)
    sonarr.lookup_series = AsyncMock(return_value=[{"title": "Frieren", "tvdbId": 424759}])
    sonarr.add_series = AsyncMock(return_value={"success": True})

    overseerr = MagicMock()
    overseerr.is_configured = False

    bridge = ArrBridgeManager(
        sonarr_client=sonarr,
        radarr_client=radarr,
        overseerr_client=overseerr,
        trakt_client=trakt,
        simkl_client=simkl,
        notifier_service=MagicMock(),
        settings=settings,
    )
    result = await bridge.sync_watchlist()
    assert result["added"]["movies"] == 1
    assert result["added"]["shows"] == 1
    assert radarr.add_movie.await_count == 1
    call_kwargs = radarr.add_movie.await_args.kwargs
    assert call_kwargs["root_folder_path"] == "/movies-ptw"
    assert call_kwargs["quality_profile_id"] == 7
    assert call_kwargs["tags"] == [3, 9]
    assert sonarr.add_series.await_count == 1
    sonarr_kwargs = sonarr.add_series.await_args.kwargs
    assert sonarr_kwargs["root_folder_path"] == "/movies-ptw"
    assert sonarr_kwargs["tags"] == [3, 9]


@pytest.mark.asyncio
async def test_api_arr_sources_crud_and_auth(runtime, monkeypatch) -> None:
    monkeypatch.setattr(runtime.Config, "ALLOW_OPEN_ADMIN", False)
    async with make_async_test_client(runtime.app) as client:
        assert (await client.get("/api/arr/sources")).status_code == 401
        assert (
            await client.post("/api/arr/sources", json={"source_type": "simkl_watchlist", "name": "PTW"})
        ).status_code == 401

        monkeypatch.setattr(runtime.Config, "ALLOW_OPEN_ADMIN", True)
        bad = await client.post(
            "/api/arr/sources",
            json={"source_type": "mdblist_url", "name": "Bad", "url": "http://127.0.0.1/list.json"},
        )
        assert bad.status_code == 422

        created = await client.post(
            "/api/arr/sources",
            json={"source_type": "simkl_watchlist", "name": "Simkl PTW", "tags": [1, 2]},
        )
        assert created.status_code == 200
        sources = created.json()["sources"]
        assert len(sources) == 1
        src_id = sources[0]["id"]

        listed = await client.get("/api/arr/sources")
        assert listed.status_code == 200
        assert len(listed.json()["sources"]) == 1

        deleted = await client.delete(f"/api/arr/sources/{src_id}")
        assert deleted.status_code == 200
        assert (await client.delete("/api/arr/sources/missing")).status_code == 404
