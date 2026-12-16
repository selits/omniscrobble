"""Regression tests for Omniscrobble Playback Recovery Plan (Phases 0-9)."""

from __future__ import annotations

import asyncio
import json
import logging
from collections import Counter
from unittest.mock import AsyncMock

import httpx
import pytest

from app.clients.plex_api_client import PlexApiClient
from app.plex_parser import parse_plex_session, parse_plex_webhook
from app.runtime import MAX_PLEX_AWAITING_FAST_RETRIES, PLEX_AWAITING_MEASUREMENT_RETRY_SECONDS
from app.services.completion_policy import CompletionPolicy
from app.services.playback_manager import PlaybackManager
from tests.helpers import (
    _ensure_servers_enabled_for_tests,  # noqa: F401
    drain_runtime_tasks,
    make_async_test_client,
)

pytestmark = pytest.mark.usefixtures("_ensure_servers_enabled_for_tests")


def _firetv_omitb_webhook(
    event: str = "media.play",
    *,
    offset_ms: int | None = None,
    duration_ms: int = 2_100_000,
    rating_key: str = "60301",
    episode: int = 3,
    episode_title: str = "The Hothouse Flower",
    account_id: str | int = 1001,
    username: str = "fixture-viewer",
    player_uuid: str = "firetv-device-uuid-1",
    server_uuid: str = "plex-server-uuid-1",
) -> dict:
    metadata: dict = {
        "type": "episode",
        "grandparentTitle": "Only Murders in the Building",
        "grandparentYear": 2021,
        "parentIndex": 6,
        "index": episode,
        "title": episode_title,
        "ratingKey": rating_key,
        "duration": duration_ms,
        "librarySectionTitle": "TV Shows",
        "Guid": [{"id": "imdb://tt33000003"}, {"id": "tvdb://9900603"}],
    }
    if offset_ms is not None:
        metadata["viewOffset"] = offset_ms
    return {
        "event": event,
        "user": True,
        "Account": {"id": account_id, "title": username},
        "Server": {"uuid": server_uuid, "title": "HomePlex"},
        "Player": {"uuid": player_uuid, "title": "Fire TV Cube", "device": "AFTGAZL"},
        "Metadata": metadata,
    }


def _firetv_session_row(
    *,
    offset_ms: int | None = 420_000,
    duration_ms: int = 2_100_000,
    state: str = "playing",
    rating_key: str = "60301",
    account_id: str | int = "1001",
    account_title: str = "fixture-viewer",
    player_id: str = "firetv-device-uuid-1",
    session_id: str | None = "firetv-session-1",
    session_key: str | None = None,
) -> dict:
    row: dict = {
        "type": "episode",
        "ratingKey": rating_key,
        "duration": duration_ms,
        "User": {"id": account_id, "title": account_title},
        "Player": {"machineIdentifier": player_id, "state": state, "title": "Fire TV Cube"},
        "librarySectionTitle": "TV Shows",
    }
    if offset_ms is not None:
        row["viewOffset"] = offset_ms
    if session_id is not None:
        row["Session"] = {"id": session_id}
    if session_key is not None:
        row["sessionKey"] = session_key
    return row


def _configure_playback_rules(runtime) -> None:
    runtime.settings_mgr.update_rules_settings(
        {"scrobble_threshold": 80, "movie_scrobble_threshold": 90, "min_duration_seconds": 300}
    )


@pytest.mark.asyncio
async def test_t01_normal_firetv_playback_matches_session_and_releases_deferred_start(runtime, monkeypatch):
    _configure_playback_rules(runtime)
    now = 1_000_000.0
    monkeypatch.setattr(runtime, "clock", lambda: now)
    monkeypatch.setattr(runtime, "monotonic", lambda: now)
    monkeypatch.setattr(runtime.playback_mgr, "_clock", lambda: now)

    async def fast_sleep(seconds: float) -> None:
        nonlocal now
        now += seconds
        await asyncio.sleep(0)

    monkeypatch.setattr(runtime, "sleep", fast_sleep)
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    trakt_start = AsyncMock(return_value={"action": "start"})
    monkeypatch.setattr(runtime.trakt, "scrobble_start", trakt_start)

    plex = runtime.reverse_sync_mgr.plex
    monkeypatch.setattr(plex, "base_url", "https://plex.example.test")
    monkeypatch.setattr(plex, "token", "fixture-plex-token")

    def respond(request):
        if request.url.path == "/identity":
            return httpx.Response(200, json={"MediaContainer": {"machineIdentifier": "plex-server-uuid-1"}})
        return httpx.Response(
            200,
            json={"MediaContainer": {"size": 1, "Metadata": [_firetv_session_row(offset_ms=420_000)]}},
        )

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(respond)) as plex_http,
        make_async_test_client(runtime.app) as client,
    ):
        monkeypatch.setattr(plex, "_external_client", plex_http)
        res = await client.post("/webhook", json=_firetv_omitb_webhook("media.play"))
        assert res.status_code == 200
        await drain_runtime_tasks(runtime)

        sessions = (await client.get("/api/playback")).json()["active_sessions"]
        assert len(sessions) == 1
        assert sessions[0]["progress"] == 20.0
        assert sessions[0]["progress_available"] is True
        assert sessions[0]["progress_state"] == "measured"
        assert sessions[0]["progress_source"] == "plex_poll"
        trakt_start.assert_awaited_once()
        assert trakt_start.await_args.kwargs["progress"] == 20.0


@pytest.mark.asyncio
async def test_t02_t33_unknown_vs_measured_zero_progress_and_deferred_scrobble_logging(runtime, monkeypatch, caplog):
    _configure_playback_rules(runtime)
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.trakt, "sync_history", AsyncMock(return_value={"added": {"episodes": 1}}))

    policy = CompletionPolicy(runtime.settings_mgr, runtime.Config)
    unknown_decision = policy.decide("episode", None)
    zero_decision = policy.decide("episode", 0.0)
    assert unknown_decision.progress_available is False
    assert unknown_decision.progress_state == "unknown"
    assert zero_decision.progress_available is True
    assert zero_decision.progress_state == "measured"

    async with make_async_test_client(runtime.app) as client:
        with caplog.at_level(logging.INFO):
            await client.post("/webhook", json=_firetv_omitb_webhook("media.play", offset_ms=None))
            active_unknown = (await client.get("/api/playback")).json()["active_sessions"][0]
            assert active_unknown["progress_available"] is False
            assert active_unknown["progress_state"] == "unknown"
            assert active_unknown["progress_source"] == "none"

            deferred_unknown = await client.post(
                "/webhook", json=_firetv_omitb_webhook("media.scrobble", offset_ms=None)
            )
            assert deferred_unknown.json()["reason"] == "below_completion_threshold"

            await client.post("/webhook", json=_firetv_omitb_webhook("media.pause", offset_ms=0))
            active_zero = (await client.get("/api/playback")).json()["active_sessions"][0]
            assert active_zero["progress"] == 0.0
            assert active_zero["progress_available"] is True
            assert active_zero["progress_state"] == "measured"
            assert active_zero["progress_source"] == "playback_event"

            deferred_zero = await client.post("/webhook", json=_firetv_omitb_webhook("media.scrobble", offset_ms=0))
            assert deferred_zero.json()["reason"] == "below_completion_threshold"

    messages = [record.getMessage() for record in caplog.records if "Completion deferred:" in record.getMessage()]
    assert any("progress unavailable, required 80.0%" in msg for msg in messages)
    assert any("progress 0.0%, required 80.0%" in msg for msg in messages)
    runtime.trakt.sync_history.assert_not_awaited()


@pytest.mark.asyncio
async def test_t03_delayed_firetv_session_recovers_via_adaptive_retry_and_bounds_unmatched_polls(runtime, monkeypatch):
    _configure_playback_rules(runtime)
    now = 1_000_000.0
    monkeypatch.setattr(runtime, "clock", lambda: now)
    monkeypatch.setattr(runtime, "monotonic", lambda: now)
    monkeypatch.setattr(runtime.playback_mgr, "_clock", lambda: now)

    async def fast_sleep(seconds: float) -> None:
        nonlocal now
        now += seconds
        await asyncio.sleep(0)

    monkeypatch.setattr(runtime, "sleep", fast_sleep)
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    trakt_start = AsyncMock(return_value={"action": "start"})
    monkeypatch.setattr(runtime.trakt, "scrobble_start", trakt_start)

    plex = runtime.reverse_sync_mgr.plex
    monkeypatch.setattr(plex, "base_url", "https://plex.example.test")
    monkeypatch.setattr(plex, "token", "fixture-plex-token")

    responses = [
        [],
        [_firetv_session_row(offset_ms=630_000)],
    ]

    def respond(request):
        if request.url.path == "/identity":
            return httpx.Response(200, json={"MediaContainer": {"machineIdentifier": "plex-server-uuid-1"}})
        rows = responses.pop(0) if responses else []
        return httpx.Response(200, json={"MediaContainer": {"size": len(rows), "Metadata": rows}})

    sleep_intervals: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleep_intervals.append(seconds)
        if len(sleep_intervals) >= 2:
            raise asyncio.CancelledError()

    monkeypatch.setattr(runtime, "sleep", fake_sleep)

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(respond)) as plex_http,
        make_async_test_client(runtime.app) as client,
    ):
        monkeypatch.setattr(plex, "_external_client", plex_http)
        await client.post("/webhook", json=_firetv_omitb_webhook("media.play", offset_ms=None))
        await drain_runtime_tasks(runtime)
        assert runtime._plex_poll_status["state"] == "awaiting_measurement"
        assert runtime._plex_poll_status["retry_scheduled"] is True

        await runtime.scrobble_heartbeat_worker_loop()
        assert sleep_intervals == [PLEX_AWAITING_MEASUREMENT_RETRY_SECONDS, 60.0]
        assert runtime._plex_poll_status["state"] == "measured"
        assert runtime._plex_poll_status["retry_scheduled"] is False
        await drain_runtime_tasks(runtime)
        trakt_start.assert_awaited_once()
        assert trakt_start.await_args.kwargs["progress"] == 30.0

    # Verify bounded retry cap when /status/sessions remains unmatched and media.pause triggers targeted refresh.
    runtime.playback_mgr.clear()
    runtime._plex_awaiting_retry_counts.clear()
    pause_calls = 0

    def empty_respond(request):
        nonlocal pause_calls
        if request.url.path == "/identity":
            return httpx.Response(200, json={"MediaContainer": {"machineIdentifier": "plex-server-uuid-1"}})
        pause_calls += 1
        return httpx.Response(200, json={"MediaContainer": {"size": 0}})

    bounded_sleeps: list[float] = []

    async def bounded_sleep(seconds: float) -> None:
        bounded_sleeps.append(seconds)
        if len(bounded_sleeps) > MAX_PLEX_AWAITING_FAST_RETRIES:
            raise asyncio.CancelledError()

    monkeypatch.setattr(runtime, "sleep", bounded_sleep)
    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(empty_respond)) as plex_http,
        make_async_test_client(runtime.app) as client,
    ):
        monkeypatch.setattr(plex, "_external_client", plex_http)
        await client.post("/webhook", json=_firetv_omitb_webhook("media.pause", offset_ms=None))
        await drain_runtime_tasks(runtime)
        assert pause_calls == 1
        await runtime.scrobble_heartbeat_worker_loop()

    assert bounded_sleeps[:MAX_PLEX_AWAITING_FAST_RETRIES] == [PLEX_AWAITING_MEASUREMENT_RETRY_SECONDS] * (
        MAX_PLEX_AWAITING_FAST_RETRIES
    )
    assert bounded_sleeps[-1] == 60.0
    assert runtime._plex_poll_status["retry_scheduled"] is False


@pytest.mark.parametrize(
    ("webhook_overrides", "session_overrides", "expected_strategy"),
    [
        (
            {
                "server_uuid": "PLEX-SERVER-UUID-1",
                "player_uuid": "FIRETV-DEVICE-UUID-1",
                "rating_key": "/library/metadata/60301",
            },
            {
                "player_id": "firetv-device-uuid-1",
                "rating_key": "60301",
            },
            "normalized_id",
        ),
        (
            {},
            {"session_id": None, "session_key": "/status/sessions/42"},
            "exact_id",
        ),
        (
            {"account_id": 1, "username": "OwnerName"},
            {"account_id": "998877", "account_title": "ownername"},
            "owner_account_alias",
        ),
    ],
)
@pytest.mark.asyncio
async def test_t04_identifier_normalization_session_key_and_owner_alias(
    webhook_overrides, session_overrides, expected_strategy
):
    manager = PlaybackManager(clock=lambda: 1000.0)
    webhook_payload = _firetv_omitb_webhook("media.play", **webhook_overrides)
    media = parse_plex_webhook(webhook_payload)
    assert media is not None
    session = manager.update_playback(media, state="playing")
    candidates = manager.plex_poll_candidates([])

    row = _firetv_session_row(offset_ms=840_000, **session_overrides)
    observation = parse_plex_session(row)
    assert observation is not None

    outcomes: Counter[str] = Counter()
    diagnostics: dict = {}
    matched = manager.apply_plex_poll(
        "plex-server-uuid-1",
        [observation],
        candidates,
        lambda _media: True,
        outcomes=outcomes,
        diagnostics=diagnostics,
    )

    assert matched == 1
    assert outcomes["measured"] == 1
    assert diagnostics["strategies"] == {expected_strategy: 1}
    assert session["observed_offset_ms"] == 840_000


@pytest.mark.asyncio
async def test_t05_t20_t21_rejects_ambiguous_cross_user_and_cross_device_sessions():
    manager = PlaybackManager(clock=lambda: 1000.0)
    media = parse_plex_webhook(_firetv_omitb_webhook("media.play"))
    assert media is not None
    manager.update_playback(media, state="playing")
    candidates = manager.plex_poll_candidates([])

    # Cross-user session with same title/item/device must not match.
    other_user = parse_plex_session(_firetv_session_row(account_id="2002", account_title="partner-viewer"))
    assert other_user is not None
    outcomes: Counter[str] = Counter()
    diagnostics: dict = {}
    assert (
        manager.apply_plex_poll(
            "plex-server-uuid-1",
            [other_user],
            candidates,
            lambda _m: True,
            outcomes=outcomes,
            diagnostics=diagnostics,
        )
        == 0
    )
    assert outcomes["no_exact_match"] == 1
    assert diagnostics["mismatch_reasons"] == {"account_id_mismatch": 1}

    # Cross-device session for same user/item must not match.
    other_device = parse_plex_session(_firetv_session_row(player_id="appletv-device-uuid-2"))
    assert other_device is not None
    outcomes.clear()
    diagnostics.clear()
    assert (
        manager.apply_plex_poll(
            "plex-server-uuid-1",
            [other_device],
            candidates,
            lambda _m: True,
            outcomes=outcomes,
            diagnostics=diagnostics,
        )
        == 0
    )
    assert outcomes["no_exact_match"] == 1
    assert diagnostics["mismatch_reasons"] == {"player_id_mismatch": 1}

    # Duplicate ambiguous observations must not pick arbitrarily.
    dup1 = parse_plex_session(_firetv_session_row(session_id="s1"))
    dup2 = parse_plex_session(_firetv_session_row(session_id="s2"))
    assert dup1 is not None and dup2 is not None
    outcomes.clear()
    diagnostics.clear()
    assert (
        manager.apply_plex_poll(
            "plex-server-uuid-1",
            [dup1, dup2],
            candidates,
            lambda _m: True,
            outcomes=outcomes,
            diagnostics=diagnostics,
        )
        == 0
    )
    assert outcomes["ambiguous_match"] == 1


@pytest.mark.asyncio
async def test_t06_t08_t09_episode_transition_backward_seek_and_forward_estimate_guard(runtime, monkeypatch):
    _configure_playback_rules(runtime)
    now = 1_000_000.0
    monkeypatch.setattr(runtime, "clock", lambda: now)
    monkeypatch.setattr(runtime, "monotonic", lambda: now)
    monkeypatch.setattr(runtime.playback_mgr, "_clock", lambda: now)

    async def fast_sleep(seconds: float) -> None:
        nonlocal now
        now += seconds
        await asyncio.sleep(0)

    monkeypatch.setattr(runtime, "sleep", fast_sleep)
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.trakt, "scrobble_start", AsyncMock(return_value={"action": "start"}))
    monkeypatch.setattr(runtime.trakt, "scrobble_pause", AsyncMock(return_value={"action": "pause"}))
    monkeypatch.setattr(runtime.trakt, "scrobble_stop", AsyncMock(return_value={"action": "scrobble"}))
    history = AsyncMock(return_value={"added": {"episodes": 1}})
    monkeypatch.setattr(runtime.trakt, "sync_history", history)

    async with make_async_test_client(runtime.app) as client:
        # Episode 3 starts at 75%, advances by clock estimate beyond 80%; unmeasured scrobble must defer (T09).
        await client.post(
            "/webhook",
            json=_firetv_omitb_webhook("media.play", offset_ms=1_575_000, duration_ms=2_100_000),
        )
        first_gen = next(iter(runtime.playback_mgr.sessions.values()))["_generation"]
        now += 300.0
        estimated_view = (await client.get("/api/playback")).json()["active_sessions"][0]
        assert estimated_view["progress"] > 80.0
        assert estimated_view["progress_state"] == "stale"

        deferred = await client.post("/webhook", json=_firetv_omitb_webhook("media.scrobble", offset_ms=None))
        assert deferred.json()["status"] == "deferred"
        history.assert_not_awaited()

        # Backward seek to 40% updates authoritative position (T08).
        await client.post(
            "/webhook",
            json=_firetv_omitb_webhook("media.pause", offset_ms=840_000, duration_ms=2_100_000),
        )
        rewound = (await client.get("/api/playback")).json()["active_sessions"][0]
        assert rewound["progress"] == 40.0
        assert rewound["progress_state"] == "measured"

        # Transition to Episode 4 clears previous episode progress and starts new generation (T06).
        await client.post(
            "/webhook",
            json=_firetv_omitb_webhook(
                "media.play",
                offset_ms=None,
                rating_key="60302",
                episode=4,
                episode_title="Episode Four",
                duration_ms=2_200_000,
            ),
        )
        next_session = (await client.get("/api/playback")).json()["active_sessions"][0]
        assert next_session["episode"] == 4
        assert next_session["progress"] == 0.0
        assert next_session["progress_available"] is False
        assert next_session["progress_state"] == "unknown"
        assert next(iter(runtime.playback_mgr.sessions.values()))["_generation"] != first_gen


@pytest.mark.asyncio
async def test_t35_sanitized_diagnostic_bundle_exposes_match_diagnostics_without_raw_identifiers(runtime, monkeypatch):
    _configure_playback_rules(runtime)
    monkeypatch.setattr(runtime, "is_admin_request", lambda _request: True)
    plex = runtime.reverse_sync_mgr.plex
    monkeypatch.setattr(plex, "base_url", "https://plex.example.test")
    monkeypatch.setattr(plex, "token", "fixture-plex-token")

    rows_holder: list[dict] = []

    def respond(request):
        if request.url.path == "/identity":
            return httpx.Response(200, json={"MediaContainer": {"machineIdentifier": "plex-server-uuid-1"}})
        return httpx.Response(200, json={"MediaContainer": {"size": len(rows_holder), "Metadata": rows_holder}})

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(respond)) as plex_http,
        make_async_test_client(runtime.app) as client,
    ):
        monkeypatch.setattr(plex, "_external_client", plex_http)
        runtime.playback_mgr.update_playback(parse_plex_webhook(_firetv_omitb_webhook("media.play")))

        # 1. Empty sessions response
        rows_holder[:] = []
        assert await runtime._refresh_plex_playback(kind="targeted")
        report_empty = (await client.get("/api/diagnostics/bundle")).json()["plex_playback_poll"]
        assert report_empty["candidate_count"] == 1
        assert report_empty["session_count"] == 0
        assert report_empty["match_diagnostics"]["mismatch_reasons"] == {"empty_sessions_response": 1}
        assert report_empty["retry_scheduled"] is True

        # 2. Rating key mismatch
        rows_holder[:] = [_firetv_session_row(rating_key="99999")]
        assert await runtime._refresh_plex_playback(kind="targeted")
        report_rating = (await client.get("/api/diagnostics/bundle")).json()["plex_playback_poll"]
        assert report_rating["session_count"] == 1
        assert report_rating["match_diagnostics"]["mismatch_reasons"] == {"rating_key_mismatch": 1}

        serialized = json.dumps(report_rating)
        for sensitive in (
            "plex-server-uuid-1",
            "firetv-device-uuid-1",
            "fixture-viewer",
            "Only Murders",
            "The Hothouse Flower",
            "60301",
            "99999",
        ):
            assert sensitive not in serialized


@pytest.mark.asyncio
async def test_plex_api_client_records_raw_session_count_and_session_key_fallback():
    def respond(request):
        if request.url.path == "/identity":
            return httpx.Response(200, json={"MediaContainer": {"machineIdentifier": "plex-server-uuid-1"}})
        return httpx.Response(
            200,
            json={
                "MediaContainer": {
                    "size": 2,
                    "Metadata": [
                        _firetv_session_row(session_id=None, session_key="/status/sessions/7"),
                        {
                            "type": "episode",
                            "ratingKey": "60302",
                            "User": {"id": "1001"},
                            "Player": {"state": "playing"},
                        },
                    ],
                }
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        client = PlexApiClient(base_url="https://plex.example.test", token="fixture-token", client=http)
        server_id, observations = await client.get_playback_sessions()

    assert server_id == "plex-server-uuid-1"
    assert client.playback_raw_session_count == 2
    assert client.playback_parse_rejections == {"missing_player_id": 1}
    assert len(observations) == 1
    assert observations[0].session_id == "session_key:/status/sessions/7"


@pytest.mark.asyncio
async def test_t07_pause_resume_lifecycle_deferred_start_resets_heartbeat_and_rejects_obsolete_starts(
    runtime, monkeypatch
):
    _configure_playback_rules(runtime)
    now = 1_000_000.0
    monkeypatch.setattr(runtime, "clock", lambda: now)
    monkeypatch.setattr(runtime, "monotonic", lambda: now)
    monkeypatch.setattr(runtime.playback_mgr, "_clock", lambda: now)

    async def fast_sleep(seconds: float) -> None:
        nonlocal now
        now += seconds
        await asyncio.sleep(0)

    monkeypatch.setattr(runtime, "sleep", fast_sleep)
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    trakt_start = AsyncMock(return_value={"action": "start"})
    trakt_pause = AsyncMock(return_value={"action": "pause"})
    monkeypatch.setattr(runtime.trakt, "scrobble_start", trakt_start)
    monkeypatch.setattr(runtime.trakt, "scrobble_pause", trakt_pause)

    plex = runtime.reverse_sync_mgr.plex
    monkeypatch.setattr(plex, "base_url", "https://plex.example.test")
    monkeypatch.setattr(plex, "token", "fixture-plex-token")
    rows_holder: list[dict] = []

    def respond(request):
        if request.url.path == "/identity":
            return httpx.Response(200, json={"MediaContainer": {"machineIdentifier": "plex-server-uuid-1"}})
        return httpx.Response(200, json={"MediaContainer": {"size": len(rows_holder), "Metadata": rows_holder}})

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(respond)) as plex_http,
        make_async_test_client(runtime.app) as client,
    ):
        monkeypatch.setattr(plex, "_external_client", plex_http)
        await client.post("/webhook", json=_firetv_omitb_webhook("media.play", offset_ms=None))
        await drain_runtime_tasks(runtime)
        trakt_start.assert_not_awaited()
        session = next(iter(runtime.playback_mgr.sessions.values()))
        first_hb = session["last_heartbeat_at"]

        # Advance 15s before measurement arrives via poll; deferred Trakt start resets heartbeat timestamp.
        now += 15.0
        rows_holder[:] = [_firetv_session_row(offset_ms=210_000)]
        assert await runtime._refresh_plex_playback(kind="targeted")
        await drain_runtime_tasks(runtime)
        trakt_start.assert_awaited_once()
        assert session["last_heartbeat_at"] == now > first_hb

        # Pausing with offset clears obsolete deferred starts if a second offsetless play gets paused before poll.
        now += 10.0
        await client.post("/webhook", json=_firetv_omitb_webhook("media.pause", offset_ms=420_000))
        trakt_pause.assert_awaited_once()
        assert trakt_pause.await_args.args[0]["progress"] == 20.0

        # Resume -> replacement play invalidates old generation so old heartbeat reset cannot mutate new session.
        old_gen = session["_generation"]
        old_key = session["key"]
        await client.post(
            "/webhook",
            json=_firetv_omitb_webhook("media.play", offset_ms=0, rating_key="60302", episode=4, episode_title="Ep 4"),
        )
        assert not runtime.playback_mgr.record_heartbeat_for_generation(old_key, old_gen)


@pytest.mark.parametrize(
    ("media_type", "offset_ms", "duration_ms", "threshold_updates", "expect_watched"),
    [
        ("episode", 1_785_000, 2_100_000, {"scrobble_threshold": 80}, True),  # 85% episode -> watched
        ("episode", 1_470_000, 2_100_000, {"scrobble_threshold": 80}, False),  # 70% episode -> deferred
        ("movie", 5_100_000, 6_000_000, {"movie_scrobble_threshold": 90}, False),  # 85% movie < 90% -> deferred
    ],
)
@pytest.mark.asyncio
async def test_t10_t23_item_metadata_offset_fallback_respects_threshold(
    runtime, monkeypatch, media_type, offset_ms, duration_ms, threshold_updates, expect_watched
):
    _configure_playback_rules(runtime)
    runtime.settings_mgr.update_rules_settings(threshold_updates)
    now = 1_000_000.0
    monkeypatch.setattr(runtime, "clock", lambda: now)
    monkeypatch.setattr(runtime, "monotonic", lambda: now)
    monkeypatch.setattr(runtime.playback_mgr, "_clock", lambda: now)

    async def fast_sleep(seconds: float) -> None:
        nonlocal now
        now += seconds
        await asyncio.sleep(0)

    monkeypatch.setattr(runtime, "sleep", fast_sleep)
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.trakt, "scrobble_start", AsyncMock(return_value={"action": "start"}))
    trakt_stop = AsyncMock(return_value={"action": "scrobble"})
    trakt_history = AsyncMock(return_value={"added": {"episodes": 1, "movies": 1}})
    monkeypatch.setattr(runtime.trakt, "scrobble_stop", trakt_stop)
    monkeypatch.setattr(runtime.trakt, "sync_history", trakt_history)

    plex = runtime.reverse_sync_mgr.plex
    monkeypatch.setattr(plex, "base_url", "https://plex.example.test")
    monkeypatch.setattr(plex, "token", "fixture-plex-token")

    rating_key = "60301" if media_type == "episode" else "90101"

    def respond(request):
        if request.url.path == "/identity":
            return httpx.Response(200, json={"MediaContainer": {"machineIdentifier": "plex-server-uuid-1"}})
        if request.url.path == "/status/sessions":
            return httpx.Response(200, json={"MediaContainer": {"size": 0}})
        assert request.url.path == f"/library/metadata/{rating_key}"
        return httpx.Response(
            200,
            json={
                "MediaContainer": {
                    "size": 1,
                    "Metadata": [
                        {
                            "type": media_type,
                            "ratingKey": rating_key,
                            "duration": duration_ms,
                            "viewOffset": offset_ms,
                            "viewCount": 0,
                            "librarySectionTitle": "TV Shows" if media_type == "episode" else "Movies",
                        }
                    ],
                }
            },
        )

    def make_webhook(event: str, *, with_offset: int | None = None) -> dict:
        if media_type == "episode":
            payload = _firetv_omitb_webhook(event, offset_ms=with_offset, duration_ms=duration_ms, account_id=1)
            payload["owner"] = True
            return payload
        return {
            "event": event,
            "owner": True,
            "Account": {"id": 1, "title": "fixture-viewer"},
            "Server": {"uuid": "plex-server-uuid-1"},
            "Player": {"uuid": "firetv-device-uuid-1", "title": "Fire TV Cube"},
            "Metadata": {
                "type": "movie",
                "title": "Fixture Movie",
                "year": 2025,
                "ratingKey": rating_key,
                "duration": duration_ms,
                "librarySectionTitle": "Movies",
                **({"viewOffset": with_offset} if with_offset is not None else {}),
            },
        }

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(respond)) as plex_http,
        make_async_test_client(runtime.app) as client,
    ):
        monkeypatch.setattr(plex, "_external_client", plex_http)
        await client.post("/webhook", json=make_webhook("media.play", with_offset=0))
        now += 121.0
        res = await client.post("/webhook", json=make_webhook("media.scrobble", with_offset=None))
        await drain_runtime_tasks(runtime)

    if expect_watched:
        assert res.json()["action"] == "mark_watched"
        trakt_stop.assert_awaited_once()
        assert trakt_stop.await_args.args[0]["progress"] == 85.0
    else:
        assert res.json()["status"] == "deferred"
        trakt_stop.assert_not_awaited()
        trakt_history.assert_not_awaited()


@pytest.mark.parametrize(
    ("threshold", "owner_flag", "last_viewed_delta", "expect_delivered"),
    [
        (80, True, 5, True),  # Production Fire TV repro: 80% threshold, owner, fresh lastViewedAt
        (95, True, 5, False),  # Threshold > 90% cannot be established by Plex's 90% scrobble mark
        (80, False, 5, False),  # Non-owner account cannot use owner metadata corroboration
        (80, True, -120, False),  # Stale lastViewedAt predating this viewing generation is rejected
    ],
)
@pytest.mark.asyncio
async def test_t10_corroborated_plex_scrobble_uses_direct_history_and_respects_policy(
    runtime, monkeypatch, threshold, owner_flag, last_viewed_delta, expect_delivered
):
    from unittest.mock import MagicMock

    _configure_playback_rules(runtime)
    runtime.settings_mgr.update_rules_settings({"scrobble_threshold": threshold})
    now = 1_700_000_000.0
    monkeypatch.setattr(runtime, "clock", lambda: now)
    monkeypatch.setattr(runtime, "monotonic", lambda: now)
    monkeypatch.setattr(runtime.playback_mgr, "_clock", lambda: now)

    async def fast_sleep(seconds: float) -> None:
        nonlocal now
        now += seconds
        await asyncio.sleep(0)

    monkeypatch.setattr(runtime, "sleep", fast_sleep)
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.trakt, "scrobble_start", AsyncMock(return_value={"action": "start"}))
    trakt_stop = AsyncMock(return_value={"action": "scrobble"})
    trakt_history = AsyncMock(return_value={"added": {"episodes": 1}})
    monkeypatch.setattr(runtime.trakt, "scrobble_stop", trakt_stop)
    monkeypatch.setattr(runtime.trakt, "sync_history", trakt_history)

    runtime.settings_mgr.set_tracker_enabled("simkl", True)
    monkeypatch.setattr(runtime.simkl, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.simkl, "is_enabled", lambda: True)
    simkl_history = AsyncMock(return_value={"added": {"episodes": 1}})
    monkeypatch.setattr(runtime.simkl, "sync_history", simkl_history)

    partner_trakt = MagicMock()
    partner_trakt.is_authenticated.return_value = True
    partner_trakt.sync_history = AsyncMock(return_value={"added": {"episodes": 1}})
    monkeypatch.setattr(runtime.Config, "CO_WATCH_USER", "partner_user")
    runtime.cowatch_mgr.add_show("Only Murders in the Building")

    plex = runtime.reverse_sync_mgr.plex
    monkeypatch.setattr(plex, "base_url", "https://plex.example.test")
    monkeypatch.setattr(plex, "token", "fixture-plex-token")
    play_started_at = int(now)

    def respond(request):
        if request.url.path == "/identity":
            return httpx.Response(200, json={"MediaContainer": {"machineIdentifier": "plex-server-uuid-1"}})
        if request.url.path == "/status/sessions":
            return httpx.Response(200, json={"MediaContainer": {"size": 0}})
        return httpx.Response(
            200,
            json={
                "MediaContainer": {
                    "size": 1,
                    "Metadata": [
                        {
                            "type": "episode",
                            "ratingKey": "60301",
                            "duration": 2_100_000,
                            "viewCount": 1,
                            "lastViewedAt": play_started_at + last_viewed_delta,
                            "librarySectionTitle": "TV Shows",
                        }
                    ],
                }
            },
        )

    play_payload = _firetv_omitb_webhook("media.play", offset_ms=None, account_id=1 if owner_flag else 2002)
    play_payload["owner"] = owner_flag
    scrobble_payload = _firetv_omitb_webhook("media.scrobble", offset_ms=None, account_id=1 if owner_flag else 2002)
    scrobble_payload["owner"] = owner_flag

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(respond)) as plex_http,
        make_async_test_client(runtime.app) as client,
    ):
        monkeypatch.setattr(plex, "_external_client", plex_http)
        monkeypatch.setattr(
            runtime.user_mgr,
            "get_client",
            lambda u: partner_trakt if u == "partner_user" else runtime.trakt,
        )
        await client.post("/webhook", json=play_payload)
        now += 15.0
        res = await client.post("/webhook", json=scrobble_payload)
        await drain_runtime_tasks(runtime)

    if expect_delivered:
        assert res.json()["action"] == "mark_watched"
        trakt_stop.assert_not_awaited()  # Never fabricates 100% progress onto /scrobble/stop.
        trakt_history.assert_awaited_once()
        simkl_history.assert_awaited_once()
        partner_trakt.sync_history.assert_awaited_once()
    else:
        assert res.json()["status"] == "deferred"
        trakt_stop.assert_not_awaited()
        trakt_history.assert_not_awaited()
        simkl_history.assert_not_awaited()
        partner_trakt.sync_history.assert_not_awaited()


@pytest.mark.asyncio
async def test_t11_t12_t13_t14_t15_t32_thresholds_and_duplicate_completion_prevention(runtime, monkeypatch):
    _configure_playback_rules(runtime)
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.trakt, "scrobble_start", AsyncMock(return_value={"action": "start"}))
    trakt_stop = AsyncMock(return_value={"action": "scrobble"})
    trakt_history = AsyncMock(return_value={"added": {"movies": 1, "episodes": 1}})
    monkeypatch.setattr(runtime.trakt, "scrobble_stop", trakt_stop)
    monkeypatch.setattr(runtime.trakt, "sync_history", trakt_history)

    async with make_async_test_client(runtime.app) as client:
        # T11: Episode abandoned at 79% remains unwatched.
        await client.post("/webhook", json=_firetv_omitb_webhook("media.play", offset_ms=0))
        await client.post("/webhook", json=_firetv_omitb_webhook("media.stop", offset_ms=1_659_000))  # 79%
        trakt_history.assert_not_awaited()
        trakt_stop.assert_awaited_once()

        # T13 & T15 & T32: Episode exceeds 80% -> one logical history delivery; duplicate scrobble/stop suppressed.
        trakt_stop.reset_mock()
        await client.post(
            "/webhook",
            json=_firetv_omitb_webhook("media.play", offset_ms=0, rating_key="60302", episode=4, episode_title="Ep 4"),
        )
        scrobble = _firetv_omitb_webhook(
            "media.scrobble", offset_ms=1_785_000, rating_key="60302", episode=4, episode_title="Ep 4"
        )
        first = await client.post("/webhook", json=scrobble)
        second = await client.post("/webhook", json=scrobble)
        late_stop = await client.post(
            "/webhook",
            json=_firetv_omitb_webhook(
                "media.stop", offset_ms=1_995_000, rating_key="60302", episode=4, episode_title="Ep 4"
            ),
        )
        assert first.json()["action"] == "mark_watched"
        assert second.json()["status"] == "ignored"
        assert late_stop.json()["status"] == "ignored"
        trakt_stop.assert_awaited_once()

        # T12 & T14: Movie below 90% stays unwatched; movie >= 90% completes.
        trakt_stop.reset_mock()
        movie_play = {
            "event": "media.play",
            "Account": {"id": 1001, "title": "fixture-viewer"},
            "Server": {"uuid": "plex-server-uuid-1"},
            "Player": {"uuid": "firetv-device-uuid-1", "title": "Fire TV"},
            "Metadata": {
                "type": "movie",
                "title": "Threshold Film",
                "year": 2025,
                "ratingKey": "901",
                "duration": 6_000_000,
                "viewOffset": 0,
            },
        }
        await client.post("/webhook", json=movie_play)
        await client.post(
            "/webhook",
            json={**movie_play, "event": "media.stop", "Metadata": {**movie_play["Metadata"], "viewOffset": 5_100_000}},
        )
        trakt_stop.assert_not_awaited()  # 85% movie stop withheld (< 90% app threshold, >= 80% Trakt native).

        await client.post("/webhook", json=movie_play)
        done = await client.post(
            "/webhook",
            json={**movie_play, "event": "media.stop", "Metadata": {**movie_play["Metadata"], "viewOffset": 5_460_000}},
        )
        assert done.json()["action"] == "scrobble_stop"
        trakt_stop.assert_awaited_once()


@pytest.mark.parametrize("failing_tracker", ["trakt", "simkl"])
@pytest.mark.asyncio
async def test_t16_t17_independent_tracker_completion_recovery_without_resending_succeeded_tracker(
    runtime, monkeypatch, failing_tracker
):
    _configure_playback_rules(runtime)
    now = 1_700_000_000.0
    monkeypatch.setattr(runtime, "clock", lambda: now)
    monkeypatch.setattr(runtime, "monotonic", lambda: now)
    monkeypatch.setattr(runtime.playback_mgr, "_clock", lambda: now)
    monkeypatch.setattr(runtime.queue_mgr, "_clock", lambda: now)

    runtime.settings_mgr.set_tracker_enabled("simkl", True)
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.simkl, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.simkl, "is_enabled", lambda: True)

    trakt_outcomes = [
        {"status": 429, "error": "rate_limit"} if failing_tracker == "trakt" else {"added": {"episodes": 1}},
        {"added": {"episodes": 1}},
    ]
    simkl_outcomes = [
        {"status": 429, "error": "rate_limit"} if failing_tracker == "simkl" else {"added": {"episodes": 1}},
        {"added": {"episodes": 1}},
    ]
    trakt_history = AsyncMock(side_effect=lambda *_a, **_kw: trakt_outcomes.pop(0))
    simkl_history = AsyncMock(side_effect=lambda *_a, **_kw: simkl_outcomes.pop(0))
    monkeypatch.setattr(runtime.trakt, "scrobble_start", AsyncMock(return_value={"action": "start"}))
    monkeypatch.setattr(runtime.trakt, "sync_history", trakt_history)
    monkeypatch.setattr(runtime.simkl, "scrobble_start", AsyncMock(return_value={"action": "start"}))
    monkeypatch.setattr(runtime.simkl, "sync_history", simkl_history)

    async with make_async_test_client(runtime.app) as client:
        # Episode at exact 80% uses sync_history on both Trakt and Simkl.
        await client.post("/webhook", json=_firetv_omitb_webhook("media.play", offset_ms=0))
        res = await client.post("/webhook", json=_firetv_omitb_webhook("media.scrobble", offset_ms=1_680_000))
        assert res.json()["action"] == "mark_watched"
        await drain_runtime_tasks(runtime)

    assert trakt_history.await_count == 1
    assert simkl_history.await_count == 1
    assert runtime.queue_mgr.get_pending_count() == 1

    # Replaying the queue recovers ONLY the failed tracker without resending the tracker that succeeded.
    await runtime.process_queue(
        runtime.trakt,
        runtime.queue_mgr,
        user_mgr=runtime.user_mgr,
        on_result=runtime.record_queue_delivery,
        simkl_client=runtime.simkl,
        eligibility_policy=runtime.multi_tracker.eligibility,
        settings_manager=runtime.settings_mgr,
        collection_enabled=runtime.config.SYNC_COLLECTION,
    )
    assert runtime.queue_mgr.get_pending_count() == 0
    if failing_tracker == "trakt":
        assert trakt_history.await_count == 2
        assert simkl_history.await_count == 1
    else:
        assert simkl_history.await_count == 2
        assert trakt_history.await_count == 1

    event = runtime.recent_events[0]
    assert event["tracker_delivery"]["trakt"] == "success"
    assert event["tracker_delivery"]["simkl"] == "success"


@pytest.mark.asyncio
async def test_t28_t29_incognito_blocks_corroborated_completion_and_queued_replay(runtime, monkeypatch):
    _configure_playback_rules(runtime)
    now = 1_700_000_000.0
    monkeypatch.setattr(runtime, "clock", lambda: now)
    monkeypatch.setattr(runtime, "monotonic", lambda: now)
    monkeypatch.setattr(runtime.playback_mgr, "_clock", lambda: now)
    monkeypatch.setattr(runtime.queue_mgr, "_clock", lambda: now)
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)

    trakt_history = AsyncMock(return_value={"status": 429, "error": "rate_limit"})
    monkeypatch.setattr(runtime.trakt, "sync_history", trakt_history)

    plex = runtime.reverse_sync_mgr.plex
    monkeypatch.setattr(plex, "base_url", "https://plex.example.test")
    monkeypatch.setattr(plex, "token", "fixture-plex-token")

    def respond(request):
        if request.url.path == "/identity":
            return httpx.Response(200, json={"MediaContainer": {"machineIdentifier": "plex-server-uuid-1"}})
        if request.url.path == "/status/sessions":
            return httpx.Response(200, json={"MediaContainer": {"size": 0}})
        return httpx.Response(
            200,
            json={
                "MediaContainer": {
                    "size": 1,
                    "Metadata": [
                        {
                            "type": "episode",
                            "ratingKey": "60301",
                            "duration": 2_100_000,
                            "viewCount": 1,
                            "lastViewedAt": int(now) + 1,
                            "librarySectionTitle": "TV Shows",
                        }
                    ],
                }
            },
        )

    play_payload = _firetv_omitb_webhook("media.play", offset_ms=None, account_id=1)
    play_payload["owner"] = True
    scrobble_payload = _firetv_omitb_webhook("media.scrobble", offset_ms=None, account_id=1)
    scrobble_payload["owner"] = True

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(respond)) as plex_http,
        make_async_test_client(runtime.app) as client,
    ):
        monkeypatch.setattr(plex, "_external_client", plex_http)
        await client.post("/webhook", json=play_payload)
        await client.post("/webhook", json=scrobble_payload)
        await drain_runtime_tasks(runtime)

    from app.services.queue_manager import ELIGIBILITY_MEDIA_KEY

    assert runtime.queue_mgr.get_pending_count() == 1
    queued = runtime.queue_mgr.get_item(1, include_eligibility=True)
    assert queued is not None
    assert queued[ELIGIBILITY_MEDIA_KEY]["corroborated_plex_watched"] is True
    assert queued[ELIGIBILITY_MEDIA_KEY]["progress"] is None

    # Enable Incognito before queue replay -> must withhold replay without sending to Trakt.
    runtime.incognito_mgr.activate_pause("global", duration_seconds=1800)
    await runtime.process_queue(
        runtime.trakt,
        runtime.queue_mgr,
        user_mgr=runtime.user_mgr,
        on_result=runtime.record_queue_delivery,
        simkl_client=runtime.simkl,
        eligibility_policy=runtime.multi_tracker.eligibility,
        settings_manager=runtime.settings_mgr,
        collection_enabled=runtime.config.SYNC_COLLECTION,
    )
    assert trakt_history.await_count == 1
    assert runtime.queue_mgr.get_pending_count() == 1


@pytest.mark.parametrize("incognito_on_restart", [False, True])
@pytest.mark.asyncio
async def test_t31_deferred_plex_completion_survives_restart_and_completes_or_drops_on_incognito(
    tmp_path, incognito_on_restart
):
    from app.application import create_production_app
    from tests.test_composition import owned_config

    now = 1_700_000_000.0
    release_retry = asyncio.Event()
    waiting = asyncio.Event()
    polls = 0
    trakt_requests: list[tuple[str, dict]] = []

    async def wait_retry(seconds: float) -> None:
        nonlocal now
        waiting.set()
        await release_retry.wait()
        now += seconds
        await asyncio.sleep(0)

    def make_transport():
        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal polls
            if request.url.host == "plex.example.test":
                if request.url.path == "/identity":
                    return httpx.Response(200, json={"MediaContainer": {"machineIdentifier": "plex-server-uuid-1"}})
                polls += 1
                if polls == 1:
                    return httpx.Response(503)
                return httpx.Response(
                    200,
                    json={"MediaContainer": {"size": 1, "Metadata": [_firetv_session_row(offset_ms=1_785_000)]}},
                )
            if request.url.host == "trakt.example.test":
                trakt_requests.append((request.url.path, json.loads(request.content)))
                return httpx.Response(201, json={"action": "scrobble"})
            return httpx.Response(404)

        return httpx.MockTransport(handler)

    config = owned_config(tmp_path)
    config.PLEX_URL = "https://plex.example.test"
    config.PLEX_TOKEN = "fixture-plex-token"
    config.PLEX_ENABLED = True
    config.TRAKT_CLIENT_ID = "trakt-id"
    config.TRAKT_CLIENT_SECRET = "trakt-secret"
    config.TRAKT_API_URL = "https://trakt.example.test"

    app1 = create_production_app(
        config,
        version="4.0.0",
        clock=lambda: now,
        monotonic=lambda: now,
        sleep=wait_retry,
        transport_factory=make_transport,
    )
    rt1 = app1.state.runtime
    rt1.settings_mgr.set_server_enabled("plex", True)
    rt1.settings_mgr.update_rules_settings({"scrobble_threshold": 80})
    rt1.trakt.api_url = "https://trakt.example.test"
    rt1.trakt.save_tokens(
        {"access_token": "tok", "refresh_token": "ref", "created_at": int(now), "expires_in": 7776000}
    )

    async with make_async_test_client(app1, headers={"x-webhook-secret": config.WEBHOOK_SECRET}) as client1:
        await client1.post("/webhook", json=_firetv_omitb_webhook("media.play", offset_ms=0))
        now += 121.0
        deferred = await client1.post("/webhook", json=_firetv_omitb_webhook("media.scrobble", offset_ms=None))
        assert deferred.json()["reason"] == "playback_progress_pending"
        await asyncio.wait_for(waiting.wait(), timeout=1)
    await rt1.aclose()

    # Persisted pending terminal record survives shutdown on disk.
    saved = json.loads(rt1.playback_mgr._state_path.read_text(encoding="utf-8"))
    assert len(saved["pending_plex_terminals"]) == 1

    # Simulate restart on a new app instance and release the resumed deferred task.
    waiting.clear()
    release_retry.set()
    app2 = create_production_app(
        config,
        version="4.0.0",
        clock=lambda: now,
        monotonic=lambda: now,
        sleep=wait_retry,
        transport_factory=make_transport,
    )
    rt2 = app2.state.runtime
    rt2.trakt.api_url = "https://trakt.example.test"
    if incognito_on_restart:
        rt2.incognito_mgr.activate_pause("global", duration_seconds=1800)
    assert rt2.resume_pending_plex_terminals() == 1
    await asyncio.wait_for(drain_runtime_tasks(rt2), timeout=2)
    await rt2.aclose()

    stops = [body for path, body in trakt_requests if path == "/scrobble/stop"]
    if incognito_on_restart:
        assert polls == 1
        assert stops == []
    else:
        assert polls == 2
        assert len(stops) == 1
        assert stops[0]["progress"] == 85.0
    assert not rt2.playback_mgr._pending_plex_terminal_records


@pytest.mark.asyncio
async def test_t34_out_of_order_late_pause_rejected_without_reviving_ended_session(runtime, monkeypatch):
    _configure_playback_rules(runtime)
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    trakt_pause = AsyncMock(return_value={"action": "pause"})
    monkeypatch.setattr(runtime.trakt, "scrobble_start", AsyncMock(return_value={"action": "start"}))
    monkeypatch.setattr(runtime.trakt, "scrobble_pause", trakt_pause)
    monkeypatch.setattr(runtime.trakt, "scrobble_stop", AsyncMock(return_value={"action": "scrobble"}))

    async with make_async_test_client(runtime.app) as client:
        await client.post("/webhook", json=_firetv_omitb_webhook("media.play", offset_ms=420_000))
        await client.post("/webhook", json=_firetv_omitb_webhook("media.stop", offset_ms=420_000))
        assert not runtime.playback_mgr.get_active_sessions()

        late_pause = await client.post("/webhook", json=_firetv_omitb_webhook("media.pause", offset_ms=420_000))
        assert late_pause.json()["reason"] == "playback_already_closed"
        assert not runtime.playback_mgr.get_active_sessions()
        trakt_pause.assert_not_awaited()


@pytest.mark.asyncio
async def test_t18_partner_token_expired_reauth_required_does_not_affect_primary(runtime, monkeypatch):
    _configure_playback_rules(runtime)
    now = 1_700_000_000.0
    monkeypatch.setattr(runtime, "clock", lambda: now)
    monkeypatch.setattr(runtime.trakt, "_clock", lambda: now)
    monkeypatch.setattr(runtime.Config, "CO_WATCH_USER", "partner_alpha")
    runtime.cowatch_mgr.add_show("Only Murders in the Building")

    runtime.trakt.update_credentials("trakt-id", "trakt-secret")
    runtime.trakt.api_url = "https://trakt.example.test"
    runtime.trakt.save_tokens(
        {"access_token": "primary-ok", "refresh_token": "primary-ref", "created_at": int(now), "expires_in": 7776000}
    )

    partner_trakt = runtime.user_mgr.get_client("partner_alpha")
    partner_trakt.update_credentials("trakt-id", "trakt-secret")
    partner_trakt.api_url = "https://trakt.example.test"
    monkeypatch.setattr(partner_trakt, "_clock", lambda: now)
    partner_trakt.save_tokens(
        {
            "access_token": "partner-expired-access",
            "refresh_token": "partner-revoked-refresh",
            "created_at": int(now) - 8000000,
            "expires_in": 7776000,
        }
    )

    partner_refresh_calls = 0

    def partner_handler(request: httpx.Request) -> httpx.Response:
        nonlocal partner_refresh_calls
        if request.url.path == "/oauth/token":
            partner_refresh_calls += 1
            return httpx.Response(400, json={"error": "invalid_grant", "detail": "private-partner-secret"})
        return httpx.Response(401, json={"error": "unauthorized"})

    partner_http = httpx.AsyncClient(transport=httpx.MockTransport(partner_handler))
    monkeypatch.setattr(partner_trakt, "get_client", lambda: partner_http)

    primary_stop = AsyncMock(return_value={"action": "scrobble"})
    simkl_history = AsyncMock(return_value={"action": "scrobble"})
    runtime.simkl.update_credentials("simkl-id", "simkl-secret")
    monkeypatch.setattr(runtime.trakt, "scrobble_start", AsyncMock(return_value={"action": "start"}))
    monkeypatch.setattr(runtime.trakt, "scrobble_stop", primary_stop)
    monkeypatch.setattr(runtime.simkl, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.simkl, "scrobble_start", AsyncMock(return_value={"action": "start"}))
    monkeypatch.setattr(runtime.simkl, "scrobble_stop", simkl_history)
    monkeypatch.setattr(runtime.simkl, "sync_history", simkl_history)

    async with make_async_test_client(runtime.app) as client:
        await client.post("/webhook", json=_firetv_omitb_webhook("media.play", offset_ms=420_000))
        res = await client.post("/webhook", json=_firetv_omitb_webhook("media.scrobble", offset_ms=1_800_000))
        await asyncio.wait_for(drain_runtime_tasks(runtime), timeout=2)

    assert res.status_code == 200
    assert primary_stop.await_count == 1
    assert simkl_history.await_count == 1
    assert partner_trakt._reauth_required is True
    assert partner_refresh_calls == 1

    # Second proactive/health evaluation must NOT hammer OAuth refresh again.
    health = await runtime.token_health_mgr.evaluate_trakt(partner_trakt)
    assert health["status"] == "reauth_required"
    assert health["auth_state"] == "reauth_required"
    assert health["needs_reauth"] is True
    assert partner_refresh_calls == 1

    bundle = runtime._recovery_diagnostics().diagnostic_bundle()
    assert bundle["token_health"]["partners"]["needs_reauth_count"] >= 1
    assert bundle["token_health"]["partners"]["reauth_required_count"] >= 1
    assert "private-partner-secret" not in json.dumps(bundle)
    await partner_http.aclose()


@pytest.mark.asyncio
async def test_t19_partner_reauthorized_recovers_queued_delivery_without_duplicates(runtime, monkeypatch):
    from app.services.queue_manager import process_queue

    now = 1_700_000_000.0
    monkeypatch.setattr(runtime, "clock", lambda: now)
    monkeypatch.setattr(runtime.trakt, "_clock", lambda: now)
    monkeypatch.setattr(runtime.Config, "CO_WATCH_USER", "partner_beta")

    runtime.trakt.update_credentials("trakt-id", "trakt-secret")
    runtime.trakt.save_tokens(
        {"access_token": "primary-ok", "refresh_token": "primary-ref", "created_at": int(now), "expires_in": 7776000}
    )
    primary_calls = 0

    def primary_handler(_request: httpx.Request) -> httpx.Response:
        nonlocal primary_calls
        primary_calls += 1
        return httpx.Response(201, json={"added": {"episodes": 1}})

    primary_http = httpx.AsyncClient(transport=httpx.MockTransport(primary_handler))
    monkeypatch.setattr(runtime.trakt, "get_client", lambda: primary_http)

    partner = runtime.user_mgr.get_client("partner_beta")
    partner.update_credentials("trakt-id", "trakt-secret")
    monkeypatch.setattr(partner, "_clock", lambda: now)
    partner.save_tokens(
        {
            "access_token": "old-access",
            "refresh_token": "revoked-refresh",
            "created_at": int(now) - 8000000,
            "expires_in": 7776000,
        }
    )
    partner_calls: list[str] = []

    def partner_handler(request: httpx.Request) -> httpx.Response:
        partner_calls.append(request.url.path)
        if request.url.path == "/oauth/token":
            return httpx.Response(400, json={"error": "invalid_grant"})
        if request.url.path == "/sync/history":
            auth = request.headers.get("Authorization", "")
            if auth == "Bearer fresh-partner-access":
                return httpx.Response(201, json={"added": {"episodes": 1}})
            return httpx.Response(401, json={"error": "unauthorized"})
        return httpx.Response(404)

    partner_http = httpx.AsyncClient(transport=httpx.MockTransport(partner_handler))
    monkeypatch.setattr(partner, "get_client", lambda: partner_http)

    # First refresh fails permanently and marks _reauth_required = True.
    assert await partner.refresh_token() is None
    assert partner._reauth_required is True
    assert partner_calls == ["/oauth/token"]

    media = parse_plex_webhook(_firetv_omitb_webhook("media.scrobble", offset_ms=1_800_000))
    assert media is not None
    item_id = runtime.queue_mgr.enqueue(
        "sync_history",
        media.to_trakt_history_payload(watched_at="2026-12-15T05:00:00Z"),
        error="Partner reauth needed",
        username="partner_beta",
        eligibility_media=media,
        household=True,
    )

    # While reauth is required, queue holds item safely without touching upstream or primary.
    res1 = await process_queue(
        runtime.trakt,
        runtime.queue_mgr,
        user_mgr=runtime.user_mgr,
        eligibility_policy=runtime.multi_tracker.eligibility,
        settings_manager=runtime.settings_mgr,
    )
    assert res1 == {"processed": 0, "succeeded": 0, "failed": 0}
    assert len(partner_calls) == 1
    assert primary_calls == 0
    assert runtime.queue_mgr.get_item(item_id)["status"] == "pending"

    # Reauthorize partner -> queued item delivers once without duplicates or primary traffic.
    partner.save_tokens(
        {
            "access_token": "fresh-partner-access",
            "refresh_token": "fresh-partner-refresh",
            "created_at": int(now),
            "expires_in": 7776000,
        }
    )
    assert partner._reauth_required is False
    res2 = await process_queue(
        runtime.trakt,
        runtime.queue_mgr,
        user_mgr=runtime.user_mgr,
        eligibility_policy=runtime.multi_tracker.eligibility,
        settings_manager=runtime.settings_mgr,
    )
    assert res2["succeeded"] == 1
    assert primary_calls == 0
    assert partner_calls.count("/sync/history") == 1
    assert runtime.queue_mgr.get_item(item_id)["status"] == "completed"

    # Re-running queue produces zero duplicate deliveries.
    res3 = await process_queue(
        runtime.trakt,
        runtime.queue_mgr,
        user_mgr=runtime.user_mgr,
        eligibility_policy=runtime.multi_tracker.eligibility,
        settings_manager=runtime.settings_mgr,
    )
    assert res3 == {"processed": 0, "succeeded": 0, "failed": 0}
    assert partner_calls.count("/sync/history") == 1
    await primary_http.aclose()
    await partner_http.aclose()


@pytest.mark.asyncio
async def test_t22_restart_mid_playback_recovers_active_session_safely(runtime, monkeypatch):
    _configure_playback_rules(runtime)
    now = 1_700_000_000.0
    monkeypatch.setattr(runtime, "clock", lambda: now)
    monkeypatch.setattr(runtime.playback_mgr, "_clock", lambda: now)
    state_path = runtime.playback_mgr._state_path

    start_media = parse_plex_webhook(_firetv_omitb_webhook("media.play", offset_ms=420_000))
    assert start_media is not None
    session = runtime.playback_mgr.update_playback(start_media, state="playing")
    first_generation = session["_generation"]

    # Simulate process restart with a fresh PlaybackManager reading persisted state.
    restarted = PlaybackManager(state_path=state_path, clock=lambda: now + 30.0)
    active = restarted.get_active_sessions(is_admin=True)
    assert len(active) == 1
    assert active[0]["observed_offset_ms"] == 420_000
    assert active[0]["progress"] == 21.4
    assert active[0]["progress_state"] == "estimated"

    internal = next(iter(restarted.sessions.values()))
    assert internal["_generation"] == first_generation

    # Post-restart stop updates progress cleanly without losing session continuity.
    stop_media = parse_plex_webhook(_firetv_omitb_webhook("media.stop", offset_ms=1_890_000))
    assert stop_media is not None
    stopped = restarted.stop_playback(stop_media)
    assert stopped["progress"] == 90.0
    assert not restarted.get_active_sessions()


@pytest.mark.asyncio
async def test_t24_collection_limit_is_bounded_and_isolated_from_playback(runtime, monkeypatch):
    _configure_playback_rules(runtime)
    now = 1_700_000_000.0
    monkeypatch.setattr(runtime, "clock", lambda: now)
    monkeypatch.setattr(runtime.trakt, "_clock", lambda: now)
    monkeypatch.setattr(runtime.Config, "SYNC_COLLECTION", True)
    runtime.trakt.api_url = "https://trakt.example.test"
    runtime.trakt.save_tokens(
        {"access_token": "tok", "refresh_token": "ref", "created_at": int(now), "expires_in": 7776000}
    )

    trakt_paths: list[str] = []

    def trakt_handler(request: httpx.Request) -> httpx.Response:
        trakt_paths.append(request.url.path)
        if request.url.path == "/sync/collection":
            return httpx.Response(420, json={"error": "collection_limit_reached"})
        return httpx.Response(201, json={"action": "start" if "start" in request.url.path else "scrobble"})

    http = httpx.AsyncClient(transport=httpx.MockTransport(trakt_handler))
    monkeypatch.setattr(runtime.trakt, "get_client", lambda: http)

    async with make_async_test_client(runtime.app) as client:
        lib1 = await client.post("/webhook", json=_firetv_omitb_webhook("library.new", offset_ms=None))
        lib2 = await client.post("/webhook", json=_firetv_omitb_webhook("library.new", offset_ms=None, episode=4))
        assert lib1.status_code == 200 and lib2.status_code == 200
        assert lib1.json()["result"]["code"] == "collection_limit_reached"
        assert lib2.json()["result"]["suppressed"] is True
        # Second collection call suppressed by cooldown; nothing added to offline queue.
        assert trakt_paths.count("/sync/collection") == 1
        assert runtime.queue_mgr.get_pending_count() == 0

        # Normal playback & completion scrobbling remain completely unaffected.
        play = await client.post("/webhook", json=_firetv_omitb_webhook("media.play", offset_ms=420_000))
        scrobble = await client.post("/webhook", json=_firetv_omitb_webhook("media.scrobble", offset_ms=1_890_000))
        await asyncio.wait_for(drain_runtime_tasks(runtime), timeout=2)

    assert play.status_code == 200
    assert scrobble.status_code == 200
    assert "/scrobble/start" in trakt_paths
    assert "/scrobble/stop" in trakt_paths
    await http.aclose()


@pytest.mark.asyncio
async def test_t25_invalid_ratings_snapshot_handled_safely_in_reconciliation(runtime, monkeypatch):
    from app.media_identity import movie_identity

    now = 1_700_000_000.0
    monkeypatch.setattr(runtime.Config, "REVERSE_SYNC_RATINGS", True)
    monkeypatch.setattr(runtime.trakt, "_clock", lambda: now)
    runtime.trakt.update_credentials("trakt-id", "trakt-secret")
    runtime.trakt.api_url = "https://trakt.example.test"
    runtime.trakt.save_tokens(
        {"access_token": "tok", "refresh_token": "ref", "created_at": int(now), "expires_in": 7776000}
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/sync/watched/movies":
            return httpx.Response(200, json=[], headers={"X-Pagination-Page": "1", "X-Pagination-Page-Count": "1"})
        if request.url.path == "/sync/watched/shows":
            return httpx.Response(200, json=[], headers={"X-Pagination-Page": "1", "X-Pagination-Page-Count": "1"})
        if request.url.path == "/sync/ratings/movies":
            return httpx.Response(
                200,
                json=[
                    {"rating": 9, "movie": {"title": "Valid Movie", "year": 2024, "ids": {"imdb": "tt1234567"}}},
                    {"rating": 8, "movie": {"title": "No Year No IDs", "ids": {}}},
                ],
                headers={"X-Pagination-Page": "1", "X-Pagination-Page-Count": "1", "X-Pagination-Item-Count": "2"},
            )
        if request.url.path == "/sync/ratings/episodes":
            return httpx.Response(
                200,
                json=[],
                headers={"X-Pagination-Page": "1", "X-Pagination-Page-Count": "1", "X-Pagination-Item-Count": "0"},
            )
        return httpx.Response(404)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(runtime.trakt, "get_client", lambda: http)

    rows, rejected = await runtime.trakt.get_ratings_for_reconciliation("movies")
    assert len(rows) == 1
    assert rejected == 1

    with pytest.raises(RuntimeError, match="invalid media identity"):
        await runtime.trakt.get_ratings("movies")

    library = await runtime.reverse_sync_mgr._load_trakt_library(runtime.trakt)
    valid_key = movie_identity("movie", {"title": "Valid Movie", "year": 2024, "ids": {"imdb": "tt1234567"}})
    assert library.movie_ratings.match(valid_key).value == 9
    assert "trakt_movies_ratings_unusable_rows:1" in runtime.reverse_sync_mgr._last_scan_warnings
    await http.aclose()


@pytest.mark.asyncio
async def test_t26_oversized_webhook_rejected_with_413(runtime):
    from app.application import WEBHOOK_BODY_LIMIT_BYTES

    oversized_payload = b"x" * (WEBHOOK_BODY_LIMIT_BYTES + 1024)
    async with make_async_test_client(runtime.app) as client:
        res = await client.post(
            "/webhook",
            content=oversized_payload,
            headers={"content-type": "application/json"},
        )

    assert res.status_code == 413
    assert "exceeds" in res.json()["detail"].lower()
    assert not runtime.playback_mgr.get_active_sessions()


@pytest.mark.asyncio
async def test_t27_valid_multipart_webhook_processed(runtime, monkeypatch):
    _configure_playback_rules(runtime)
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.trakt, "scrobble_start", AsyncMock(return_value={"action": "start"}))
    payload_json = json.dumps(_firetv_omitb_webhook("media.play", offset_ms=420_000))
    files = {
        "payload": (None, payload_json, "application/json"),
        "thumb": ("thumb.jpg", b"\xff\xd8\xff\xe0dummy-jpeg", "image/jpeg"),
    }
    async with make_async_test_client(runtime.app) as client:
        res = await client.post("/webhook", files=files)
        await asyncio.wait_for(drain_runtime_tasks(runtime), timeout=2)

    assert res.status_code == 200
    sessions = runtime.playback_mgr.get_active_sessions(is_admin=True)
    assert len(sessions) == 1
    assert sessions[0]["title"] == "Only Murders in the Building S06E03 - The Hothouse Flower"
    assert sessions[0]["progress"] == 20.0


@pytest.mark.asyncio
async def test_t30_repeated_http_400_classified_sanitized_and_bounded(runtime, monkeypatch, caplog):
    now = 1_700_000_000.0
    monkeypatch.setattr(runtime.trakt, "_clock", lambda: now)
    monkeypatch.setattr(runtime.simkl, "_clock", lambda: now)
    runtime.trakt.update_credentials("trakt-id", "trakt-secret")
    runtime.simkl.update_credentials("simkl-id", "simkl-secret")

    runtime.trakt.save_tokens(
        {
            "access_token": "trakt-acc",
            "refresh_token": "secret-trakt-refresh-tok",
            "created_at": int(now) - 8000000,
            "expires_in": 7776000,
        }
    )
    runtime.simkl.save_tokens(
        {
            "access_token": "simkl-acc",
            "refresh_token": "secret-simkl-refresh-tok",
            "created_at": int(now) - 700000,
            "expires_in": 604800,
        }
    )

    trakt_refresh_attempts = 0
    simkl_refresh_attempts = 0

    def trakt_handler(request: httpx.Request) -> httpx.Response:
        nonlocal trakt_refresh_attempts
        if request.url.path == "/oauth/token":
            trakt_refresh_attempts += 1
            return httpx.Response(400, json={"error": "invalid_grant", "secret_leak": "RAW_TRAKT_BODY_SENTINEL"})
        if request.url.path == "/oauth/device/token":
            return httpx.Response(400, json={"error": "authorization_pending"})
        return httpx.Response(404)

    def simkl_handler(request: httpx.Request) -> httpx.Response:
        nonlocal simkl_refresh_attempts
        if request.url.path == "/oauth2/token":
            data = request.content.decode("utf-8", errors="ignore")
            if "grant_type=refresh_token" in data:
                simkl_refresh_attempts += 1
                return httpx.Response(400, json={"error": "invalid_grant", "secret_leak": "RAW_SIMKL_BODY_SENTINEL"})
            return httpx.Response(400, json={"error": "authorization_pending"})
        return httpx.Response(404)

    trakt_http = httpx.AsyncClient(transport=httpx.MockTransport(trakt_handler))
    simkl_http = httpx.AsyncClient(transport=httpx.MockTransport(simkl_handler))
    monkeypatch.setattr(runtime.trakt, "get_client", lambda: trakt_http)
    monkeypatch.setattr(runtime.simkl, "get_client", lambda: simkl_http)

    with caplog.at_level(logging.DEBUG):
        assert await runtime.trakt.refresh_token() is None
        assert await runtime.trakt.refresh_token() is None
        poll_trakt = await runtime.trakt.poll_for_token("dev-code-1")

        assert await runtime.simkl.refresh_access_token() is False
        assert await runtime.simkl.refresh_access_token() is False
        poll_simkl = await runtime.simkl.poll_device_pin("PIN1", device_code="dev-code-2")

    assert poll_trakt["status"] == "pending"
    assert poll_simkl["status"] == "pending"
    assert trakt_refresh_attempts == 1
    assert simkl_refresh_attempts == 1
    assert "operation=oauth_token_refresh" in caplog.text
    assert "operation=oauth_device_poll" in caplog.text
    assert "RAW_TRAKT_BODY_SENTINEL" not in caplog.text
    assert "RAW_SIMKL_BODY_SENTINEL" not in caplog.text
    assert "secret-trakt-refresh-tok" not in caplog.text
    assert "secret-simkl-refresh-tok" not in caplog.text
    await trakt_http.aclose()
    await simkl_http.aclose()


def test_phase8_dashboard_playback_deferred_and_reauth_indicators():
    from app.services.dashboard_cards import (
        ActivePlaybackCardView,
        CowatchAccountView,
        CowatchCardView,
        render_active_playback_card,
        render_cowatch_card,
        render_status_badge,
        render_tracker_delivery_badges,
    )

    unknown_view = ActivePlaybackCardView.from_raw(
        [
            {
                "state": "playing",
                "username": "viewer",
                "title": "Only Murders in the Building S06E03",
                "progress": 0.0,
                "progress_available": False,
                "progress_state": "unknown",
            }
        ],
        None,
        is_admin=True,
    )
    unknown_html = render_active_playback_card(unknown_view, movie_threshold=90.0, episode_threshold=80.0)
    assert "Progress unavailable" in unknown_html
    assert "Playback detected · awaiting Plex progress measurement" in unknown_html

    ending_view = ActivePlaybackCardView.from_raw(
        [
            {
                "state": "ending",
                "username": "viewer",
                "title": "Only Murders in the Building S06E03",
                "progress": 0.0,
                "progress_available": False,
                "progress_state": "unknown",
            }
        ],
        None,
        is_admin=True,
    )
    ending_html = render_active_playback_card(ending_view, movie_threshold=90.0, episode_threshold=80.0)
    assert "Completion deferred · waiting for Plex verification" in ending_html

    assert "⏳ Deferred" in render_status_badge("mark_watched", "deferred")
    assert "Deferred pending verification" in render_tracker_delivery_badges({"trakt": "deferred"})

    cowatch_html = render_cowatch_card(
        CowatchCardView(
            cw_user="partner1",
            cw_user_display="partner1",
            cw_shows=("Only Murders in the Building",),
            cw_devices=(),
            configured_users=(
                CowatchAccountView(
                    username="partner1",
                    is_cowatch_target=True,
                    authenticated=True,
                    auth_state="reauth_required",
                    needs_reauth=True,
                ),
            ),
            cw_trackers={"trakt": {"authenticated": True, "auth_state": "reauth_required", "needs_reauth": True}},
            sonarr_configured=False,
            cowatch_movies=False,
            is_admin=True,
            is_demo=False,
            raw_username="viewer",
            household_rules=(),
        ),
        mask_username_fn=str,
    )
    assert "Reauth Required" in cowatch_html
    assert "Reauthorize &rarr;" in cowatch_html

