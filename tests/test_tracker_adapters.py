"""Provider delivery contracts preserve coordinator policy and public results."""

import asyncio
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio

from app.plex_parser import ParsedMedia
from app.services.eligibility import EligibilityPolicy
from app.services.multi_tracker import MultiTrackerManager

TRACKERS = ["trakt", "simkl", "tmdb", "anilist", "mal", "letterboxd"]


@pytest_asyncio.fixture
async def dispatch(monkeypatch):
    manager = MultiTrackerManager.__new__(MultiTrackerManager)
    settings = MagicMock()
    settings.is_tracker_enabled.return_value = True
    settings.is_media_allowed.return_value = (True, "allowed")
    manager._settings = settings
    manager.eligibility = EligibilityPolicy(
        media_filter=settings.is_media_allowed, tracker_enabled=settings.is_tracker_enabled
    )
    manager.config = SimpleNamespace(get_threshold=lambda media_type: 90)
    manager._clock = lambda: 1_700_000_000.0
    manager._notifier = SimpleNamespace(send_failure_alert=AsyncMock())
    manager.anime_resolver = SimpleNamespace(resolve=AsyncMock(return_value=None))
    clients = {}
    methods = [
        "scrobble_start",
        "scrobble_pause",
        "scrobble_stop",
        "sync_history",
        "sync_ratings",
        "remove_history",
        "sync_watchlist",
        "sync_rating",
        "log_movie_entry",
        "log_episode",
        "add_to_watchlist",
        "update_progress",
        "update_rating",
        "delete_progress",
    ]
    for tracker in TRACKERS:
        client = MagicMock()
        client.is_authenticated.return_value = True
        client.is_enabled.return_value = True
        client.is_configured.return_value = True
        for method in methods:
            client.attach_mock(AsyncMock(return_value={"status": "success", "provider": tracker}), method)
        clients[tracker] = client
        if tracker != "trakt":
            setattr(manager, f"{tracker}_client", client)
    tasks = []

    def create_task(call):
        task = asyncio.create_task(call)
        tasks.append(task)
        return task

    manager.task_factory = create_task

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromtimestamp(1_700_000_000.0, tz)

    monkeypatch.setattr("app.plex_parser.datetime", FrozenDateTime)
    harness = SimpleNamespace(manager=manager, clients=clients, settings=settings, tasks=tasks, results=[])
    yield harness
    if tasks:
        await asyncio.gather(*tasks)


def media(media_type="movie", **kwargs):
    fields = dict(
        event="media.scrobble",
        username="viewer",
        media_type=media_type,
        title="Example",
        show_title="Series" if media_type != "movie" else None,
        year=2024,
        show_year=2020,
        season=0,
        episode=0,
        ids={"imdb": "tt1234567", "tmdb": 42},
        progress=37,
    )
    fields.update(kwargs)
    return ParsedMedia(**fields)


@pytest.mark.asyncio
@pytest.mark.parametrize("media_type", ["movie", "episode", "show"])
@pytest.mark.parametrize(
    "action,progress,method",
    [
        ("start", 5, "scrobble_start"),
        ("pause", 0, "scrobble_pause"),
        ("stop", 90, "scrobble_stop"),
    ],
)
async def test_coordinator_playback_preserves_provider_calls_and_completion_boundary(
    dispatch, media_type, action, progress, method
):
    h = dispatch
    m = h.manager
    item = media(media_type)
    result = await m.dispatch_scrobble(action, item, h.clients["trakt"], progress, selected_trackers=TRACKERS)
    h.results.append(result)
    assert result["action"] == action and result["progress"] == progress
    for tracker in ("trakt", "simkl"):
        getattr(h.clients[tracker], method).assert_awaited_once_with(item, progress=progress)
        h.clients[tracker].sync_history.assert_not_awaited()
        assert result[tracker] == {"status": "success", "provider": tracker}
    completion = action == "scrobble" or (action == "stop" and progress >= 90)
    assert h.clients["tmdb"].sync_watchlist.await_count == int(completion)
    assert h.clients["letterboxd"].log_movie_entry.await_count == int(completion and media_type == "movie")
    assert m.anime_resolver.resolve.await_count == int(completion)


@pytest.mark.asyncio
@pytest.mark.parametrize("media_type", ["movie", "episode", "show"])
@pytest.mark.parametrize("tracker", ["trakt", "simkl"])
async def test_below_threshold_stop_keeps_native_provider_watch_rules_safe(dispatch, media_type, tracker):
    h = dispatch
    result = await h.manager.dispatch_scrobble("stop", media(media_type), h.clients["trakt"], 89, [tracker])
    if tracker == "trakt":
        h.clients[tracker].scrobble_stop.assert_not_awaited()
        assert result["skipped"][tracker]["status"] == "skipped"
    else:
        h.clients[tracker].scrobble_stop.assert_awaited_once()
        assert h.clients[tracker].scrobble_stop.await_args.kwargs == {"progress": 89, "min_progress": 100}
        assert tracker in result["trackers"]
    h.clients[tracker].sync_history.assert_not_awaited()


@pytest.mark.asyncio
async def test_dispatch_uses_effective_runtime_threshold(dispatch):
    h = dispatch
    h.settings.get_effective_threshold.return_value = 80
    item = media("movie")
    await h.manager.dispatch_scrobble("stop", item, h.clients["trakt"], 85, selected_trackers=TRACKERS)
    assert h.clients["tmdb"].sync_watchlist.await_count == 1
    h.clients["tmdb"].reset_mock()
    h.settings.get_effective_threshold.return_value = 90
    await h.manager.dispatch_scrobble("stop", item, h.clients["trakt"], 85, selected_trackers=TRACKERS)
    assert h.clients["tmdb"].sync_watchlist.await_count == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("tracker", ["trakt", "simkl"])
async def test_below_threshold_stop_honors_runtime_settings(dispatch, tracker):
    h = dispatch
    h.settings.get_effective_threshold.return_value = 90
    result = await h.manager.dispatch_scrobble("stop", media(), h.clients["trakt"], 85, [tracker])
    if tracker == "trakt":
        h.clients[tracker].scrobble_stop.assert_not_awaited()
        assert "80%" in result["skipped"][tracker]["reason"]
    else:
        h.clients[tracker].scrobble_stop.assert_awaited_once()
        assert h.clients[tracker].scrobble_stop.await_args.kwargs == {"progress": 85, "min_progress": 100}
        assert tracker in result["trackers"]
    h.clients[tracker].sync_history.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("tracker", ["trakt", "simkl"])
async def test_stop_below_native_completion_boundary_saves_progress(dispatch, tracker):
    h = dispatch
    result = await h.manager.dispatch_scrobble("stop", media(), h.clients["trakt"], 79, [tracker])

    h.clients[tracker].scrobble_stop.assert_awaited_once()
    assert tracker in result["trackers"]


@pytest.mark.asyncio
async def test_direct_scrobble_dispatch_rejects_progress_below_effective_threshold(dispatch):
    h = dispatch
    h.settings.get_effective_threshold.return_value = 90
    result = await h.manager.dispatch_scrobble("scrobble", media(), h.clients["trakt"], 80, TRACKERS)
    assert result["status"] == "skipped"
    for tracker in TRACKERS:
        assert not any(getattr(h.clients[tracker], name).await_count for name in ("scrobble_stop", "sync_history"))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "selection,enabled,expected",
    [
        (None, False, []),
        (None, True, ["trakt", "simkl"]),
        (["simkl"], False, []),
        (["trakt"], False, []),
        ([], True, []),
    ],
)
async def test_explicit_and_implicit_targets_honor_tracker_pause(dispatch, selection, enabled, expected):
    h = dispatch
    h.settings.is_tracker_enabled.return_value = enabled
    result = await h.manager.dispatch_scrobble("start", media(), h.clients["trakt"], 5, selected_trackers=selection)
    h.results.append(result)
    assert result["trackers"] == expected
    for tracker in ("trakt", "simkl"):
        assert h.clients[tracker].scrobble_start.await_count == int(tracker in expected)


@pytest.mark.parametrize("operation", ["start", "completion", "history", "rating", "remove"])
@pytest.mark.parametrize("guard", ["paused", "filtered", "empty_selection"])
@pytest.mark.asyncio
async def test_policy_prevents_provider_writes_across_coordinator_operations(dispatch, operation, guard):
    h = dispatch
    item = media("episode")
    h.manager.anime_resolver.resolve.return_value = {
        "is_anime": True,
        "anilist_id": 11,
        "mal_id": 22,
        "episode_number": 2,
        "episodes": 12,
    }
    selection = TRACKERS
    if guard == "paused":
        h.settings.is_tracker_enabled.return_value = False
    elif guard == "filtered":
        h.settings.is_media_allowed.return_value = (False, "Excluded library")
    else:
        selection = []
    m, trakt = h.manager, h.clients["trakt"]

    if operation in {"start", "completion"}:
        action = "start" if operation == "start" else "scrobble"
        result = await m.dispatch_scrobble(action, item, trakt, 100, selection)
    elif operation == "history":
        result = await m.dispatch_manual_scrobble(item, trakt, selection)
    elif operation == "rating":
        result = await m.dispatch_rating(item, trakt, 7, selection)
    else:
        result = await m.dispatch_unscrobble(item, trakt, selection)

    assert not (result.get("trackers") or result.get("synced_trackers") or result.get("removed_trackers"))
    assert not result.get("retry_payloads") and not h.tasks
    for client in h.clients.values():
        assert all(not method.await_count for method in vars(client).values() if isinstance(method, AsyncMock))
    if guard == "filtered":
        assert result["status"] == "skipped" and result["reason"] == "Excluded library"


@pytest.mark.parametrize("selected", [["mal"], ["myanimelist"], ["MyAnimeList", "mal"]])
@pytest.mark.asyncio
async def test_history_removal_resolves_mal_alias_once(dispatch, selected):
    h = dispatch
    h.manager.anime_resolver.resolve.return_value = {"is_anime": True, "mal_id": 22}
    result = await h.manager.dispatch_unscrobble(media("episode"), h.clients["trakt"], selected)
    assert result["removed_trackers"] == ["myanimelist"]
    h.clients["mal"].delete_progress.assert_awaited_once_with(22)


@pytest.mark.asyncio
@pytest.mark.parametrize("tracker", ["trakt", "simkl"])
@pytest.mark.parametrize("operation", ["playback", "history", "rating", "remove"])
async def test_unauthenticated_provider_is_not_called(dispatch, tracker, operation):
    h = dispatch
    h.clients[tracker].is_authenticated.return_value = False
    m = h.manager
    if operation == "playback":
        result = await m.dispatch_scrobble("start", media(), h.clients["trakt"], 5, [tracker])
    elif operation == "history":
        result = await m.dispatch_manual_scrobble(media(), h.clients["trakt"], [tracker], "original-watch-time")
    elif operation == "rating":
        result = await m.dispatch_rating(media(), h.clients["trakt"], 7, [tracker])
    else:
        result = await m.dispatch_unscrobble(media(), h.clients["trakt"], [tracker])
    h.results.append(result)
    assert (
        not result.get("trackers", [])
        and not result.get("synced_trackers", [])
        and not result.get("removed_trackers", [])
    )
    for name in ["scrobble_start", "sync_history", "sync_ratings", "remove_history"]:
        getattr(h.clients[tracker], name).assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("media_type", ["movie", "episode", "show"])
@pytest.mark.parametrize("coordinates", [(0, 0), (None, None)])
async def test_manual_history_keeps_legacy_provider_payload_and_original_time(dispatch, media_type, coordinates):
    h = dispatch
    item = media(media_type, season=coordinates[0], episode=coordinates[1])
    result = await h.manager.dispatch_manual_scrobble(
        item, h.clients["trakt"], ["trakt", "simkl"], "original-watch-time"
    )
    h.results.append(result)
    assert result == {
        "status": "success",
        "synced_trackers": ["trakt", "simkl"],
        "errors": {},
        "retryable_trackers": [],
        "tracker_error_codes": {},
        "tracker_confirmations": {"trakt": None, "simkl": None},
        "tracker_http_statuses": {},
        "unconfirmed_trackers": [],
        "retry_payloads": {},
    }
    payload = h.clients["trakt"].sync_history.call_args.args[0]
    if media_type == "episode":
        show = payload["shows"][0]
        episode = show["seasons"][0]["episodes"][0]
        assert show["title"] == "Series" and show["ids"] == item.ids and show["year"] == 2024
        assert show["seasons"][0]["number"] == (coordinates[0] if coordinates[0] is not None else 1)
        assert episode == {
            "number": coordinates[1] if coordinates[1] is not None else 1,
            "watched_at": "original-watch-time",
        }
    else:
        assert payload == {
            "movies": [{"title": "Example", "year": 2024, "ids": item.ids, "watched_at": "original-watch-time"}]
        }
    h.clients["simkl"].sync_history.assert_awaited_once_with(item, watched_at="original-watch-time")
    h.clients["trakt"].scrobble_stop.assert_not_awaited()
    h.clients["simkl"].scrobble_stop.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("tracker", ["trakt", "simkl"])
@pytest.mark.parametrize("failure", ["rate_limit", "server", "network", "exception"])
async def test_manual_failure_keeps_partial_success_retry_metadata_and_payload(dispatch, tracker, failure):
    h = dispatch
    item = media("episode")
    method = h.clients[tracker].sync_history
    if failure in {"network", "exception"}:
        method.side_effect = RuntimeError("network timeout" if failure == "network" else "invalid response")
    else:
        method.return_value = {
            "status": "error",
            "code": 429 if failure == "rate_limit" else 503,
            "error": "provider failure",
        }
    result = await h.manager.dispatch_manual_scrobble(
        item, h.clients["trakt"], ["trakt", "simkl"], "original-watch-time"
    )
    h.results.append(result)
    assert result["status"] == "success"
    assert result["synced_trackers"] == (["simkl"] if tracker == "trakt" else ["trakt"])
    assert set(result["errors"]) == {tracker}
    assert result["retryable_trackers"] == ([] if failure == "exception" else [tracker])
    if failure in {"rate_limit", "server"}:
        assert result["tracker_error_codes"] == {tracker: 429 if failure == "rate_limit" else 503}
    if tracker == "trakt" and failure != "exception":
        assert result["retry_payloads"]["trakt"] == method.call_args.args[0]
    if failure in {"network", "exception"}:
        await asyncio.gather(*h.tasks)
        h.manager.notifier.send_failure_alert.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("media_type", ["movie", "episode", "show"])
async def test_rating_keeps_provider_specific_mapping(dispatch, media_type):
    h = dispatch
    item = media(media_type)
    result = await h.manager.dispatch_rating(item, h.clients["trakt"], 7, ["trakt", "simkl"])
    h.results.append(result)
    assert result["trackers"] == ["trakt", "simkl"] and result["rating"] == 7
    h.clients["trakt"].sync_ratings.assert_awaited_once_with(item.to_trakt_rating_payload(7))
    h.clients["simkl"].sync_ratings.assert_awaited_once_with(item, rating=7)
    h.clients["simkl"].sync_history.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("media_type", ["movie", "episode", "show"])
async def test_history_removal_preserves_provider_payload_distinctions(dispatch, media_type):
    h = dispatch
    item = media(media_type)
    result = await h.manager.dispatch_unscrobble(item, h.clients["trakt"], ["trakt", "simkl"])
    h.results.append(result)
    assert result["removed_trackers"] == ["trakt", "simkl"] and not result["errors"]
    h.clients["trakt"].remove_history.assert_awaited_once_with(item.to_trakt_history_payload())
    payload = h.clients["simkl"].remove_history.call_args.args[0]
    if media_type == "movie":
        assert payload == {"movies": [{"title": "Example", "year": 2024, "ids": item.ids}]}
    else:
        assert payload == {
            "shows": [
                {
                    "title": "Series",
                    "year": 2024,
                    "ids": item.ids,
                    "seasons": [{"number": 0, "episodes": [{"number": 0}]}],
                }
            ]
        }
    h.clients["simkl"].sync_history.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["playback", "rating", "remove"])
@pytest.mark.parametrize("tracker", ["trakt", "simkl"])
async def test_provider_exception_does_not_prevent_other_destination(dispatch, operation, tracker):
    h = dispatch
    method = {"playback": "scrobble_start", "rating": "sync_ratings", "remove": "remove_history"}[operation]
    getattr(h.clients[tracker], method).side_effect = RuntimeError("provider error")
    if operation == "playback":
        result = await h.manager.dispatch_scrobble("start", media(), h.clients["trakt"], 5, ["trakt", "simkl"])
    elif operation == "rating":
        result = await h.manager.dispatch_rating(media(), h.clients["trakt"], 7, ["trakt", "simkl"])
    else:
        result = await h.manager.dispatch_unscrobble(media(), h.clients["trakt"], ["trakt", "simkl"])
    h.results.append(result)
    other = "simkl" if tracker == "trakt" else "trakt"
    getattr(h.clients[other], method).assert_awaited_once()
    if operation == "remove":
        assert result["removed_trackers"] == [other] and result["errors"] == {tracker: "provider error"}
    else:
        assert result[tracker] == {"status": "error", "error": "provider error"}
        assert result[other] == {"status": "success", "provider": other}


@pytest.mark.asyncio
@pytest.mark.parametrize("tracker", ["tmdb", "anilist", "mal", "letterboxd"])
@pytest.mark.parametrize("operation", ["history", "rating", "remove"])
async def test_other_provider_deliveries_remain_individual_and_operation_specific(dispatch, tracker, operation):
    h = dispatch
    h.manager.anime_resolver.resolve.return_value = {
        "is_anime": True,
        "anilist_id": 11,
        "mal_id": 22,
        "episode_number": 2,
        "episodes": 12,
    }
    item = media("movie" if tracker == "letterboxd" else "episode")
    if operation == "history":
        result = await h.manager.dispatch_manual_scrobble(item, h.clients["trakt"], [tracker], "original-watch-time")
        method = {
            "tmdb": "sync_watchlist",
            "anilist": "update_progress",
            "mal": "update_progress",
            "letterboxd": "log_movie_entry",
        }[tracker]
    elif operation == "rating":
        result = await h.manager.dispatch_rating(item, h.clients["trakt"], 7, [tracker])
        method = {
            "tmdb": "sync_rating",
            "anilist": "update_rating",
            "mal": "update_rating",
            "letterboxd": "log_movie_entry",
        }[tracker]
    else:
        result = await h.manager.dispatch_unscrobble(item, h.clients["trakt"], [tracker])
        method = "delete_progress" if tracker in {"anilist", "mal"} else None
    h.results.append(result)
    if method:
        getattr(h.clients[tracker], method).assert_awaited_once()
    assert not result.get("errors", {})
    h.clients["trakt"].sync_history.assert_not_awaited()
    h.clients["simkl"].sync_history.assert_not_awaited()


@pytest.mark.asyncio
async def test_simkl_uncompleted_stop_uses_pause_when_wire_position_rounds_to_one_hundred(dispatch):
    h = dispatch
    h.settings.get_effective_threshold.return_value = 100
    item = media()

    result = await h.manager.dispatch_scrobble("stop", item, h.clients["trakt"], 99.96, ["simkl"])

    assert result["trackers"] == ["simkl"]
    h.clients["simkl"].scrobble_pause.assert_awaited_once_with(item, progress=99.96)
    h.clients["simkl"].scrobble_stop.assert_not_awaited()
    h.clients["simkl"].sync_history.assert_not_awaited()
