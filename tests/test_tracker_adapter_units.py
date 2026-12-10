"""Direct provider adapters delegate once, retain mapping, and own no policies."""

import asyncio
from dataclasses import FrozenInstanceError
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.plex_parser import ParsedMedia
from app.services.multi_tracker import TRACKER_REGISTRY as COORDINATOR_REGISTRY
from app.services.multi_tracker import MultiTrackerManager
from app.services.tracker_adapters import SimklDeliveryAdapter, TraktDeliveryAdapter
from app.services.tracker_capabilities import TRACKER_REGISTRY, capability_skip_reason


def item(media_type="episode", **kwargs):
    values = dict(
        event="media.scrobble",
        username="viewer",
        media_type=media_type,
        title="Episode",
        show_title="Series",
        season=0,
        episode=0,
        year=2024,
        show_year=2020,
        progress=37,
        ids={"tvdb": 123},
    )
    values.update(kwargs)
    return ParsedMedia(**values)


@pytest.mark.parametrize("adapter_type", [TraktDeliveryAdapter, SimklDeliveryAdapter])
def test_adapter_binds_exact_client_without_owning_resources_or_credentials(adapter_type):
    client = MagicMock()
    adapter = adapter_type(client)
    assert adapter.client is client
    assert "client" not in repr(adapter)
    client.assert_not_called()
    with pytest.raises(FrozenInstanceError):
        adapter.client = MagicMock()


@pytest.mark.asyncio
@pytest.mark.parametrize("adapter_type", [TraktDeliveryAdapter, SimklDeliveryAdapter])
@pytest.mark.parametrize("operation", ["start", "pause", "stop", "history", "rating", "remove"])
@pytest.mark.parametrize("error", [RuntimeError, asyncio.CancelledError])
async def test_adapter_propagates_failure_or_cancellation_without_retry_or_replacement(adapter_type, operation, error):
    client = MagicMock()
    name = {
        "start": "scrobble_start",
        "pause": "scrobble_pause",
        "stop": "scrobble_stop",
        "history": "sync_history",
        "rating": "sync_ratings",
        "remove": "remove_history",
    }[operation]
    method = AsyncMock(side_effect=error("interrupted provider call"))
    setattr(client, name, method)
    adapter = adapter_type(client)
    with pytest.raises(error):
        if operation in {"start", "pause", "stop"}:
            await adapter.playback(operation, item(), 95)
        elif operation == "history":
            if adapter_type is TraktDeliveryAdapter:
                await adapter.write_history({"episodes": [{"ids": {"tvdb": 123}, "watched_at": "original"}]})
            else:
                await adapter.write_history(item(), "original")
        elif operation == "rating":
            await adapter.rate(item(), 7)
        else:
            await adapter.remove_history(item())
    method.assert_awaited_once()
    assert client.is_authenticated.call_count == 0
    assert client.close.call_count == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["trakt", "simkl"])
@pytest.mark.parametrize("phase,progress", [("start", 25.55), ("pause", 0.0), ("pause", 1.0), ("stop", 100.0)])
async def test_adapter_uses_real_client_mapping_and_preserves_pause_rules(
    runtime, monkeypatch, provider, phase, progress
):
    media = item()
    if provider == "trakt":
        client = runtime.trakt
        post = AsyncMock(return_value={"status": "success"})
        monkeypatch.setattr(client, "_post_authenticated", post)
        adapter = TraktDeliveryAdapter(client)
    else:
        client = runtime.simkl
        post = AsyncMock(return_value={"status": "success"})
        monkeypatch.setattr(client, "is_authenticated", lambda: True)
        monkeypatch.setattr(client, "_post", post)
        adapter = SimklDeliveryAdapter(client)
    response = await adapter.playback(phase, media, progress)
    if provider == "trakt" and phase == "pause" and progress < 1:
        assert response["status"] == "skipped"
        post.assert_not_awaited()
    else:
        post.assert_awaited_once()
        endpoint, payload = post.call_args.args
        path, _, query = endpoint.partition("?")
        assert path.endswith(f"/scrobble/{phase}")
        assert query == ("min_progress=100" if provider == "simkl" and phase == "start" else "")
        assert payload["progress"] == round(progress, 1)
        assert payload["episode"]["number"] == 0
        assert payload["episode"]["season"] == 0
        assert response == {"status": "success"}
    assert media.progress == 37


def test_trakt_manual_mapping_stays_distinct_from_live_episode_id_mapping():
    media = item()
    manual = TraktDeliveryAdapter.manual_history_payload(media, "original")
    live = media.to_trakt_history_payload(watched_at="original")
    assert live == {"episodes": [{"ids": {"tvdb": 123}, "watched_at": "original"}]}
    assert manual == {
        "shows": [
            {
                "title": "Series",
                "year": 2024,
                "ids": {"tvdb": 123},
                "seasons": [{"number": 0, "episodes": [{"number": 0, "watched_at": "original"}]}],
            }
        ]
    }
    assert media.year == 2024 and media.show_year == 2020


@pytest.mark.parametrize("media_type", ["movie", "episode", "show"])
def test_minimal_manual_and_removal_payloads_keep_absent_fields_and_defaults(media_type):
    media = item(media_type, show_title=None, year=None, ids={}, season=None, episode=None)
    history = TraktDeliveryAdapter.manual_history_payload(media, "original")
    removal = SimklDeliveryAdapter.removal_payload(media)
    if media_type == "episode":
        assert history == {
            "shows": [
                {"title": "Episode", "seasons": [{"number": 1, "episodes": [{"number": 1, "watched_at": "original"}]}]}
            ]
        }
    else:
        assert history == {"movies": [{"title": "Episode", "watched_at": "original"}]}
    if media_type == "movie":
        assert removal == {"movies": [{"title": "Episode"}]}
    else:
        assert removal == {"shows": [{"title": "Episode", "seasons": [{"number": 1, "episodes": [{"number": 1}]}]}]}


def test_registry_is_shared_and_public_copy_remains_independent():
    assert COORDINATOR_REGISTRY is TRACKER_REGISTRY
    manager = MultiTrackerManager.__new__(MultiTrackerManager)
    public = manager.get_registered_trackers()
    assert public == TRACKER_REGISTRY
    public["simkl"]["capabilities"].append("watchlist")
    public["simkl"]["media_types"].clear()
    assert TRACKER_REGISTRY["simkl"]["media_types"] == ["movie", "episode", "show"]
    assert TRACKER_REGISTRY["simkl"]["supports_watchlist"] is False
    assert "watchlist" not in TRACKER_REGISTRY["simkl"]["capabilities"]


@pytest.mark.parametrize(
    "tracker,capability,media_type,reason",
    [
        ("trakt", "history", "episode", None),
        ("simkl", "progress", "movie", None),
        ("simkl", "watchlist", "movie", "This tracker does not support watch-list updates."),
        ("MAL", "ratings", "episode", None),
        ("letterboxd", "history", "episode", "This tracker does not support episode media."),
        ("tmdb", "history", "movie", "This tracker does not support watched history."),
        ("trakt", "future", "movie", "This tracker does not support future."),
        ("unknown", "history", None, "This destination is not registered."),
    ],
)
def test_capability_reasons_and_aliases_match_coordinator(tracker, capability, media_type, reason):
    assert capability_skip_reason(tracker, capability, media_type) == reason
    assert MultiTrackerManager.capability_skip_reason(tracker, capability, media_type) == reason
