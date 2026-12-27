"""Comprehensive Phase 0 regression and M01-M32 tests for timed manual playback lifecycle."""

from __future__ import annotations

import asyncio
import json
import logging
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest

from app.config import Config
from app.plex_parser import ParsedMedia
from app.services.activity_delivery import ActivityDeliveryManager
from app.services.completion_policy import CompletionPolicy
from app.services.dashboard_cards.models import ActivePlaybackCardView
from app.services.dashboard_cards.playback_webhooks import render_active_playback_card
from app.services.eligibility import EligibilityPolicy
from app.services.incognito_manager import IncognitoManager
from app.services.incognito_store import IncognitoStore
from app.services.log_manager import LogManager
from app.services.manual_runtime import ManualRuntimeResolver, normalize_explicit_duration
from app.services.manual_scrobble import (
    ManualScrobbleRequest,
    ManualScrobbleWorkflow,
    ManualSessionControlRequest,
    ManualSessionFinishRequest,
)
from app.services.multi_tracker import MultiTrackerManager
from app.services.playback_manager import PlaybackManager
from app.services.queue_manager import QueueManager
from app.services.settings_manager import SettingsManager
from tests.helpers import _ensure_servers_enabled_for_tests, make_async_test_client  # noqa: F401

pytestmark = pytest.mark.usefixtures("_ensure_servers_enabled_for_tests")


class FakeClock:
    def __init__(self, start: float = 1_700_000_000.0) -> None:
        self.value = float(start)

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> float:
        self.value += seconds
        return self.value

    def now(self, tz: Any = None) -> datetime:
        return datetime.fromtimestamp(self.value, tz=tz or timezone.utc)


def _make_harness(
    tmp_path: Path,
    *,
    clock: FakeClock | None = None,
    monotonic: FakeClock | None = None,
    min_duration_seconds: int = 300,
    movie_threshold: float = 90.0,
    episode_threshold: float = 80.0,
    cowatch_user: str = "",
) -> dict[str, Any]:
    clk = clock or FakeClock()
    mono = monotonic or FakeClock(1000.0)

    class _Cfg(Config):
        DATA_DIR = tmp_path
        SETTINGS_FILE = tmp_path / "settings.json"
        TRAKT_TOKENS_FILE = tmp_path / "trakt.json"
        TRAKT_CLIENT_ID = "fake-id"
        TRAKT_CLIENT_SECRET = "fake-secret"
        TRAKT_API_URL = "https://api.trakt.tv"
        TMDB_API_KEY = "fake-tmdb"
        SIMKL_CLIENT_ID = "fake-simkl"
        EPISODE_SCROBBLE_THRESHOLD = episode_threshold
        MOVIE_SCROBBLE_THRESHOLD = movie_threshold
        MIN_DURATION_SECONDS = min_duration_seconds
        EXCLUDED_LIBRARIES: list[str] = []
        ALLOWED_LIBRARIES: list[str] = []
        PLEX_ALLOWED_USERS: list[str] = []
        CO_WATCH_USER = cowatch_user
        WEBHOOK_SECRET = "test-secret"
        SCROBBLE_MODE = "auto"

        @classmethod
        def get_threshold(cls, media_type: str) -> float:
            return cls.MOVIE_SCROBBLE_THRESHOLD if media_type == "movie" else cls.EPISODE_SCROBBLE_THRESHOLD

    settings_mgr = SettingsManager(_Cfg)
    settings_mgr.update_rules_settings(
        {
            "movie_scrobble_threshold": movie_threshold,
            "scrobble_threshold": episode_threshold,
            "min_duration_seconds": min_duration_seconds,
            "apply_min_duration_to_episodes": False,
        }
    )

    incognito = IncognitoManager(IncognitoStore(tmp_path / "incognito.db"), clock=clk)
    playback = PlaybackManager(
        clock=clk,
        monotonic=mono,
        state_path=tmp_path / "playback_sessions.json",
        visibility_guard=incognito.allows_active_playback,
        finished_visibility_guard=incognito.allows_finished_playback,
    )
    queue_mgr = QueueManager(db_path=tmp_path / "queue.db", clock=clk)
    logs = LogManager(config=_Cfg, attach=False)

    trakt = Mock()
    trakt.is_authenticated = Mock(return_value=True)
    trakt.scrobble_start = AsyncMock(return_value={"action": "start"})
    trakt.scrobble_pause = AsyncMock(return_value={"action": "pause"})
    trakt.scrobble_stop = AsyncMock(return_value={"action": "stop"})
    trakt.sync_history = AsyncMock(return_value={"added": {"movies": 1, "episodes": 1}})
    trakt.search_media = AsyncMock(return_value=[])
    trakt.get_movie_details = AsyncMock(return_value=None)
    trakt.get_episode_details = AsyncMock(return_value=None)
    trakt.lookup_by_external_id = AsyncMock(return_value=[])

    simkl = Mock()
    simkl.is_enabled = Mock(return_value=True)
    simkl.is_authenticated = Mock(return_value=True)
    simkl.scrobble_start = AsyncMock(return_value={"status": "success"})
    simkl.scrobble_pause = AsyncMock(return_value={"status": "success"})
    simkl.scrobble_stop = AsyncMock(return_value={"status": "success"})
    simkl.sync_history = AsyncMock(return_value={"status": "success", "item_confirmed": True, "added": {"movies": 1}})

    tmdb = Mock()
    tmdb.is_configured = Mock(return_value=True)
    tmdb.get_movie_details = AsyncMock(return_value=None)
    tmdb.get_episode_details = AsyncMock(return_value=None)

    letterboxd = Mock()
    letterboxd.is_configured = Mock(return_value=True)
    letterboxd.is_authenticated = Mock(return_value=True)
    letterboxd.log_movie_entry = AsyncMock(return_value={"status": "success"})

    anilist_client = Mock()
    anilist_client.is_enabled = Mock(return_value=False)
    anilist_client.is_authenticated = Mock(return_value=False)

    mal_client = Mock()
    mal_client.is_enabled = Mock(return_value=False)
    mal_client.is_authenticated = Mock(return_value=False)

    anime_resolver = Mock()
    anime_resolver.resolve = AsyncMock(return_value=None)

    tracker_enabled = {"trakt": True, "simkl": True, "letterboxd": True, "tmdb": False, "anilist": False, "mal": False}

    def _is_enabled(name: str) -> bool:
        return tracker_enabled.get("mal" if name == "myanimelist" else name, False)

    eligibility = EligibilityPolicy(
        media_filter=settings_mgr.is_media_allowed,
        tracker_enabled=_is_enabled,
        incognito_guard=incognito.allows_operation,
        readonly_incognito_guard=incognito.permits_operation_readonly,
        saved_viewing_guard=incognito.allows_saved_media,
        active_playback_guard=playback.admits_active_observation,
    )
    policy = CompletionPolicy(settings_mgr, _Cfg)
    multi = MultiTrackerManager(
        config=_Cfg,
        settings=settings_mgr,
        simkl_client=simkl,
        letterboxd_client=letterboxd,
        trakt_client=trakt,
        anilist_client=anilist_client,
        mal_client=mal_client,
        anime_resolver=anime_resolver,
        eligibility_policy=eligibility,
        clock=clk,
    )
    multi.is_tracker_active = lambda name: _is_enabled(name)  # type: ignore[method-assign]

    user_mgr = Mock()
    partner_client = Mock()
    partner_client.is_authenticated = Mock(return_value=True)
    partner_client.scrobble_start = AsyncMock(return_value={"action": "start"})
    partner_client.sync_history = AsyncMock(return_value={"added": {"movies": 1}})
    user_mgr.get_client = Mock(return_value=partner_client)

    notifier = Mock()
    notifier.dispatch = AsyncMock(return_value=None)
    notifier.send_failure_alert = AsyncMock(return_value=None)

    metrics = Mock()
    metrics.record_cowatch = Mock()

    entries: deque[dict[str, Any]] = deque()
    activity_events: list[tuple[ParsedMedia, str, dict[str, Any], dict[str, Any] | None]] = []
    delivery = ActivityDeliveryManager(
        events=entries,
        save_events=Mock(),
        queue=queue_mgr,
        log_manager=logs,
        notifier=notifier,
        task_factory=lambda coro: asyncio.create_task(coro),
        clock=clk,
    )

    def log_event(
        media: ParsedMedia, action: str, result: dict[str, Any], cowatch_status: dict[str, Any] | None = None
    ) -> str:
        eid = f"evt-{len(activity_events) + 1}"
        activity_events.append((media, action, result, cowatch_status))
        entries.appendleft(
            {
                "event_id": eid,
                "action": action,
                "title": media.title,
                "user": media.username,
                "tracker_delivery": delivery._tracker_delivery_from_result(result, action),
                "cowatch_status": cowatch_status,
            }
        )
        return eid

    tasks: list[asyncio.Task[Any]] = []

    def create_task(coro: Any) -> asyncio.Task[Any]:
        task = asyncio.create_task(coro)
        tasks.append(task)
        return task

    resolver = ManualRuntimeResolver(trakt=trakt, tmdb=tmdb, clock=clk)
    watch_stats = Mock()
    workflow = ManualScrobbleWorkflow(
        config=_Cfg,
        trakt=trakt,
        user_mgr=user_mgr,
        multi_tracker=multi,
        playback_mgr=playback,
        queue_mgr=queue_mgr,
        notifier=notifier,
        metrics_registry=metrics,
        logger=logging.getLogger("test.manual_lifecycle"),
        now=clk.now,
        create_task=create_task,
        log_event=log_event,
        record_watch_stat=watch_stats,
        record_queue_delivery=delivery.record_queue_delivery,
        _aggregate_delivery_status=delivery._aggregate_delivery_status,
        _tracker_delivery_from_result=delivery._tracker_delivery_from_result,
        runtime_resolver=resolver,
        completion_policy=policy,
        settings_mgr=settings_mgr,
        clock=clk,
    )

    return {
        "cfg": _Cfg,
        "clock": clk,
        "mono": mono,
        "settings": settings_mgr,
        "incognito": incognito,
        "playback": playback,
        "queue": queue_mgr,
        "logs": logs,
        "trakt": trakt,
        "simkl": simkl,
        "tmdb": tmdb,
        "letterboxd": letterboxd,
        "tracker_enabled": tracker_enabled,
        "multi": multi,
        "user_mgr": user_mgr,
        "partner": partner_client,
        "notifier": notifier,
        "metrics": metrics,
        "entries": entries,
        "activity_events": activity_events,
        "watch_stats": watch_stats,
        "resolver": resolver,
        "workflow": workflow,
        "tasks": tasks,
        "state_path": tmp_path / "playback_sessions.json",
    }


async def _drain(h: dict[str, Any]) -> None:
    if h["tasks"]:
        await asyncio.gather(*h["tasks"], return_exceptions=True)
        h["tasks"].clear()


@pytest.mark.asyncio
async def test_phase0_legacy_start_stays_start_only_without_keepalive_spam(tmp_path):
    h = _make_harness(tmp_path)
    res = await h["workflow"].scrobble(
        ManualScrobbleRequest(
            action="start",
            media_type="movie",
            title="Legacy Movie",
            year=2026,
            ids={"tmdb": 9001},
        ),
        "owner",
    )
    await _drain(h)
    assert res["manual_mode"] == "start_only"
    assert res["runtime_ms"] is None
    h["clock"].advance(3600)
    h["mono"].advance(3600)
    assert h["playback"].get_heartbeat_candidates(interval_seconds=600) == []
    assert await h["workflow"].process_due_sessions() == []
    h["trakt"].sync_history.assert_not_awaited()
    h["simkl"].sync_history.assert_not_awaited()


@pytest.mark.asyncio
async def test_m01_timed_start_with_catalog_duration_advances_estimate(tmp_path):
    h = _make_harness(tmp_path)
    res = await h["workflow"].scrobble(
        ManualScrobbleRequest(
            action="start",
            manual_mode="timed",
            media_type="movie",
            title="The Debut",
            year=2026,
            duration_ms=100 * 60_000,
            runtime_source="catalog_search",
            ids={"tmdb": 12345, "imdb": "tt1234567"},
            trackers=["trakt", "simkl"],
        ),
        "owner",
    )
    await _drain(h)
    assert res["status"] == "success"
    assert res["manual_mode"] == "timed"
    assert res["runtime_ms"] == 6_000_000
    assert res["runtime_source"] == "catalog_search"
    h["trakt"].scrobble_start.assert_awaited_once()
    h["simkl"].scrobble_start.assert_awaited_once()

    h["clock"].advance(45 * 60)
    h["mono"].advance(45 * 60)
    active = h["playback"].get_active_sessions()[0]
    assert active["is_manual"] is True
    assert active["progress_source"] == "manual_timer"
    assert active["progress_estimated"] is True
    assert active["progress"] == pytest.approx(45.0, abs=0.2)


@pytest.mark.asyncio
async def test_m02_detail_enrichment_fills_missing_runtime_and_ids(tmp_path):
    h = _make_harness(tmp_path)
    h["trakt"].get_movie_details.return_value = {
        "title": "Sample Film",
        "year": 2025,
        "runtime": 112,
        "ids": {"trakt": 555, "tmdb": 777, "imdb": "tt0000777"},
    }
    res = await h["workflow"].scrobble(
        ManualScrobbleRequest(
            action="start",
            manual_mode="timed",
            media_type="movie",
            title="Sample Film",
            year=2025,
            ids={"trakt": 555},
        ),
        "owner",
    )
    await _drain(h)
    assert res["runtime_ms"] == 112 * 60_000
    assert res["runtime_source"] == "catalog_detail"
    stored_media = h["playback"].sessions[res["session_key"]]["parsed_media"]
    assert stored_media.ids["tmdb"] == 777
    assert stored_media.ids["imdb"] == "tt0000777"


@pytest.mark.asyncio
async def test_m03_missing_invalid_or_mismatched_runtime_blocks_timed_start(tmp_path):
    h = _make_harness(tmp_path)
    # Conflicting TMDb ID mismatch must fail closed.
    h["trakt"].get_movie_details.return_value = {
        "title": "Wrong Movie",
        "year": 1999,
        "runtime": 95,
        "ids": {"trakt": 555, "tmdb": 999999},
    }
    res = await h["workflow"].scrobble(
        ManualScrobbleRequest(
            action="start",
            manual_mode="timed",
            media_type="movie",
            title="Expected Movie",
            year=2026,
            ids={"trakt": 555, "tmdb": 111111},
        ),
        "owner",
    )
    assert res["status"] == "runtime_required"
    assert res["reason_code"] == "runtime_identity_mismatch"
    assert h["playback"].sessions == {}
    h["trakt"].scrobble_start.assert_not_awaited()

    with pytest.raises(ValueError):
        normalize_explicit_duration(duration_minutes=-5)
    with pytest.raises(ValueError):
        normalize_explicit_duration(duration_ms=10_000, duration_minutes=10)


@pytest.mark.asyncio
async def test_m04_direct_entry_units_and_episode_runtime_separation(tmp_path):
    h = _make_harness(tmp_path)
    h["trakt"].get_episode_details.return_value = {
        "season": 2,
        "number": 3,
        "runtime": 42,
        "ids": {"trakt": 8001},
    }
    res = await h["workflow"].scrobble(
        ManualScrobbleRequest(
            action="start",
            manual_mode="timed",
            media_type="episode",
            show_title="Demo Series",
            title="Ep 3",
            season=2,
            episode=3,
            show_ids={"trakt": 100},
        ),
        "owner",
    )
    await _drain(h)
    assert res["runtime_ms"] == 42 * 60_000
    assert res["runtime_source"] == "catalog_detail"

    # Explicit minutes on direct entry convert cleanly without confusing units.
    res_movie = await h["workflow"].scrobble(
        ManualScrobbleRequest(
            action="start",
            manual_mode="timed",
            media_type="movie",
            title="Direct Entry Film",
            year=2026,
            duration_minutes=95,
            ids={"tmdb": 2222},
        ),
        "owner",
    )
    assert res_movie["runtime_ms"] == 95 * 60_000
    assert res_movie["runtime_source"] == "user_input"


@pytest.mark.asyncio
async def test_m05_and_m11_100min_movie_completes_once_at_90pct(tmp_path):
    h = _make_harness(tmp_path)
    res = await h["workflow"].scrobble(
        ManualScrobbleRequest(
            action="start",
            manual_mode="timed",
            media_type="movie",
            title="Hundred Min Film",
            year=2026,
            duration_minutes=100,
            ids={"tmdb": 1001, "imdb": "tt0001001"},
            trackers=["trakt", "simkl"],
        ),
        "owner",
    )
    await _drain(h)
    expected_due = res["due_at_utc"]

    # At 89% -> zero history writes.
    h["clock"].advance(89 * 60)
    h["mono"].advance(89 * 60)
    assert await h["workflow"].process_due_sessions() == []
    h["trakt"].sync_history.assert_not_awaited()
    h["simkl"].sync_history.assert_not_awaited()

    # Cross 90% -> exactly one history write per destination, active card cleared.
    h["clock"].advance(60)
    h["mono"].advance(60)
    outcomes = await h["workflow"].process_due_sessions()
    await _drain(h)
    assert len(outcomes) == 1
    assert outcomes[0]["manual_status"] == "delivered"
    assert outcomes[0]["watched_at"] == datetime.fromtimestamp(expected_due, tz=timezone.utc).isoformat()
    h["trakt"].sync_history.assert_awaited_once()
    h["simkl"].sync_history.assert_awaited_once()
    assert h["playback"].sessions == {}
    assert h["playback"].recently_finished["manual_status"] == "delivered"


@pytest.mark.asyncio
async def test_m06_min_duration_policy_blocks_short_timed_start(tmp_path):
    h = _make_harness(tmp_path, min_duration_seconds=600)
    res = await h["workflow"].scrobble(
        ManualScrobbleRequest(
            action="start",
            manual_mode="timed",
            media_type="movie",
            title="Short Clip",
            duration_minutes=5,
            ids={"tmdb": 3001},
        ),
        "owner",
    )
    assert res["status"] == "skipped"
    assert res["reason_code"] == "below_min_duration"
    assert h["playback"].sessions == {}
    h["trakt"].scrobble_start.assert_not_awaited()


@pytest.mark.asyncio
async def test_m07_pause_and_resume_exclude_paused_time(tmp_path):
    h = _make_harness(tmp_path)
    start = await h["workflow"].scrobble(
        ManualScrobbleRequest(
            action="start",
            manual_mode="timed",
            media_type="movie",
            title="Pause Test",
            duration_minutes=100,
            ids={"tmdb": 4001},
        ),
        "owner",
    )
    key, gen = start["session_key"], start["generation"]
    h["clock"].advance(30 * 60)
    h["mono"].advance(30 * 60)
    paused = await h["workflow"].pause_session(ManualSessionControlRequest(session_key=key, generation=gen), "owner")
    assert paused["status"] == "paused"
    h["trakt"].scrobble_pause.assert_awaited_once()

    h["clock"].advance(120 * 60)
    h["mono"].advance(120 * 60)
    assert await h["workflow"].process_due_sessions() == []

    resumed = await h["workflow"].resume_session(ManualSessionControlRequest(session_key=key, generation=gen), "owner")
    assert resumed["status"] == "resumed"

    # 59m more = 89m active -> still not due.
    h["clock"].advance(59 * 60)
    h["mono"].advance(59 * 60)
    assert await h["workflow"].process_due_sessions() == []

    # 1m more = 90m active -> due now.
    h["clock"].advance(60)
    h["mono"].advance(60)
    outcomes = await h["workflow"].process_due_sessions()
    await _drain(h)
    assert len(outcomes) == 1
    assert outcomes[0]["manual_status"] == "delivered"


@pytest.mark.asyncio
async def test_m08_and_m27_cancel_below_and_above_80_never_writes_history(tmp_path):
    h = _make_harness(tmp_path)
    s1 = await h["workflow"].scrobble(
        ManualScrobbleRequest(
            action="start",
            manual_mode="timed",
            media_type="movie",
            title="Cancel Early",
            duration_minutes=100,
            ids={"tmdb": 5001},
        ),
        "owner",
    )
    h["clock"].advance(20 * 60)
    h["mono"].advance(20 * 60)
    c1 = await h["workflow"].cancel_session(
        ManualSessionControlRequest(session_key=s1["session_key"], generation=s1["generation"]), "owner"
    )
    assert c1["status"] == "cancelled"
    assert h["trakt"].scrobble_stop.await_args.kwargs["progress"] < 80.0
    assert h["simkl"].scrobble_stop.await_args.kwargs["min_progress"] == 100
    assert h["simkl"].scrobble_stop.await_args.kwargs["progress"] <= 79.0

    # At 85% active, Trakt cancel MUST pause (never scrobble_stop >= 80%).
    h["trakt"].scrobble_stop.reset_mock()
    h["trakt"].scrobble_pause.reset_mock()
    s2 = await h["workflow"].scrobble(
        ManualScrobbleRequest(
            action="start",
            manual_mode="timed",
            media_type="movie",
            title="Cancel Late",
            duration_minutes=100,
            ids={"tmdb": 5002},
        ),
        "owner",
    )
    h["clock"].advance(85 * 60)
    h["mono"].advance(85 * 60)
    c2 = await h["workflow"].cancel_session(
        ManualSessionControlRequest(session_key=s2["session_key"], generation=s2["generation"]), "owner"
    )
    assert c2["status"] == "cancelled"
    h["trakt"].scrobble_stop.assert_not_awaited()
    h["trakt"].scrobble_pause.assert_awaited_once()
    h["trakt"].sync_history.assert_not_awaited()
    h["simkl"].sync_history.assert_not_awaited()


@pytest.mark.asyncio
async def test_m09_and_m10_mark_watched_converges_or_stands_alone(tmp_path):
    h = _make_harness(tmp_path)
    # M10: standalone watched
    w0 = await h["workflow"].scrobble(
        ManualScrobbleRequest(action="watched", media_type="movie", title="Standalone", ids={"tmdb": 6000}),
        "owner",
    )
    await _drain(h)
    assert w0["status"] == "success"
    assert h["trakt"].sync_history.await_count == 1

    # M09: watched during active timed session converges on same generation
    h["trakt"].sync_history.reset_mock()
    h["simkl"].sync_history.reset_mock()
    start = await h["workflow"].scrobble(
        ManualScrobbleRequest(
            action="start",
            manual_mode="timed",
            media_type="movie",
            title="Converge Film",
            duration_minutes=100,
            ids={"tmdb": 6001},
        ),
        "owner",
    )
    await _drain(h)
    w1 = await h["workflow"].scrobble(
        ManualScrobbleRequest(
            action="watched",
            media_type="movie",
            title="Converge Film",
            ids={"tmdb": 6001},
            manual_session_key=start["session_key"],
            manual_generation=start["generation"],
        ),
        "owner",
    )
    await _drain(h)
    assert w1["status"] == "success"
    # Second call with same generation converges with zero extra writes.
    w2 = await h["workflow"].scrobble(
        ManualScrobbleRequest(
            action="watched",
            media_type="movie",
            title="Converge Film",
            ids={"tmdb": 6001},
            manual_generation=start["generation"],
        ),
        "owner",
    )
    assert w2["converged"] is True
    h["clock"].advance(100 * 60)
    h["mono"].advance(100 * 60)
    assert await h["workflow"].process_due_sessions() == []
    h["trakt"].sync_history.assert_awaited_once()
    h["simkl"].sync_history.assert_awaited_once()


@pytest.mark.asyncio
async def test_m12_tracker_selection_and_history_only_targets(tmp_path):
    h = _make_harness(tmp_path)
    start = await h["workflow"].scrobble(
        ManualScrobbleRequest(
            action="start",
            manual_mode="timed",
            media_type="movie",
            title="Letterboxd Only",
            duration_minutes=100,
            ids={"tmdb": 7001},
            trackers=["letterboxd"],
        ),
        "owner",
    )
    await _drain(h)
    h["trakt"].scrobble_start.assert_not_awaited()
    h["simkl"].scrobble_start.assert_not_awaited()
    assert h["playback"].get_heartbeat_candidates(interval_seconds=600) == []
    h["clock"].advance(95 * 60)
    h["mono"].advance(95 * 60)
    outcomes = await h["workflow"].process_due_sessions()
    await _drain(h)
    assert len(outcomes) == 1
    assert start["session_key"] not in h["playback"].sessions
    h["letterboxd"].log_movie_entry.assert_called_once()
    h["trakt"].sync_history.assert_not_awaited()
    h["simkl"].sync_history.assert_not_awaited()


@pytest.mark.asyncio
async def test_m13_cowatch_intended_vs_solo_and_disconnected_partner(tmp_path):
    h = _make_harness(tmp_path, cowatch_user="partner")
    # Solo start -> partner untouched
    await h["workflow"].scrobble(
        ManualScrobbleRequest(
            action="start",
            manual_mode="timed",
            media_type="movie",
            title="Solo Film",
            duration_minutes=100,
            ids={"tmdb": 8001},
            cowatch=False,
        ),
        "owner",
    )
    await _drain(h)
    h["clock"].advance(91 * 60)
    h["mono"].advance(91 * 60)
    await h["workflow"].process_due_sessions()
    await _drain(h)
    h["partner"].sync_history.assert_not_awaited()

    # Co-watch opted-in with disconnected partner -> skipped, NO primary fallback
    h["partner"].is_authenticated.return_value = False
    await h["workflow"].scrobble(
        ManualScrobbleRequest(
            action="start",
            manual_mode="timed",
            media_type="movie",
            title="Partner Disconnected Film",
            duration_minutes=100,
            ids={"tmdb": 8002},
            cowatch=True,
        ),
        "owner",
    )
    await _drain(h)
    h["clock"].advance(91 * 60)
    h["mono"].advance(91 * 60)
    out = await h["workflow"].process_due_sessions()
    await _drain(h)
    assert out[0]["destination_outcomes"]["cowatch"]["status"] == "skipped"
    assert out[0]["cowatch_synced"] is False
    assert h["trakt"].sync_history.await_count == 2  # once per movie only


@pytest.mark.asyncio
async def test_m14_partial_rate_limit_queues_only_failed_tracker_with_fixed_timestamp(tmp_path):
    h = _make_harness(tmp_path)
    h["simkl"].sync_history.return_value = {"status": "error", "code": 429, "error": "HTTP 429"}
    res = await h["workflow"].scrobble(
        ManualScrobbleRequest(
            action="start",
            manual_mode="timed",
            media_type="movie",
            title="Rate Limited Film",
            duration_minutes=100,
            ids={"tmdb": 9002},
            trackers=["trakt", "simkl"],
        ),
        "owner",
    )
    await _drain(h)
    h["clock"].advance(90 * 60)
    h["mono"].advance(90 * 60)
    out = await h["workflow"].process_due_sessions()
    await _drain(h)
    assert out[0]["manual_status"] == "partial"
    assert out[0]["destination_outcomes"]["trakt"]["status"] == "delivered"
    assert out[0]["destination_outcomes"]["simkl"]["status"] == "queued"
    assert h["queue"].get_pending_count() == 1
    queued_item = h["queue"].get_item(1)
    assert queued_item is not None
    assert queued_item["event_type"] == "simkl_sync_history"
    assert queued_item["status"] == "pending"
    assert (
        queued_item["payload"]["watched_at"] == datetime.fromtimestamp(res["due_at_utc"], tz=timezone.utc).isoformat()
    )


@pytest.mark.asyncio
async def test_m15_and_m16_timeout_quarantines_and_unconfirmed_2xx_never_delivers(tmp_path):
    # M15: 503 / timeout -> quarantined failed (no automatic retry)
    h = _make_harness(tmp_path)
    h["trakt"].sync_history.return_value = {"error": "HTTP 503", "status": 503}
    h["simkl"].sync_history.return_value = {"status": "success", "item_confirmed": False, "not_found": {"movies": [1]}}
    await h["workflow"].scrobble(
        ManualScrobbleRequest(
            action="start",
            manual_mode="timed",
            media_type="movie",
            title="Ambiguous Film",
            duration_minutes=100,
            ids={"tmdb": 9010},
            trackers=["trakt", "simkl"],
        ),
        "owner",
    )
    await _drain(h)
    h["notifier"].dispatch.reset_mock()
    h["clock"].advance(90 * 60)
    h["mono"].advance(90 * 60)
    out = await h["workflow"].process_due_sessions()
    await _drain(h)
    assert out[0]["manual_status"] == "uncertain"
    assert out[0]["destination_outcomes"]["trakt"]["retry_disposition"] == "confirm_history"
    assert out[0]["destination_outcomes"]["simkl"]["item_confirmed"] is False
    assert out[0]["destination_outcomes"]["simkl"]["retry_disposition"] == "manual_only"
    assert h["queue"].get_pending_count() == 0
    assert h["queue"].get_all_count()["failed"] == 1  # only Trakt 503; unconfirmed 2xx is NOT queued
    h["notifier"].dispatch.assert_not_awaited()


@pytest.mark.asyncio
async def test_m17_concurrent_completion_and_cancel_in_flight(tmp_path):
    h = _make_harness(tmp_path)
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_sync(_payload: Any) -> dict[str, Any]:
        started.set()
        await release.wait()
        return {"added": {"movies": 1}}

    h["trakt"].sync_history.side_effect = slow_sync
    res = await h["workflow"].scrobble(
        ManualScrobbleRequest(
            action="start",
            manual_mode="timed",
            media_type="movie",
            title="Race Film",
            duration_minutes=100,
            ids={"tmdb": 9100},
            trackers=["trakt"],
        ),
        "owner",
    )
    await _drain(h)
    h["clock"].advance(90 * 60)
    h["mono"].advance(90 * 60)

    worker_task = asyncio.create_task(h["workflow"].process_due_sessions())
    await started.wait()

    cancel_res = await h["workflow"].cancel_session(
        ManualSessionControlRequest(session_key=res["session_key"], generation=res["generation"]), "owner"
    )
    assert cancel_res["status"] == "completion_in_flight"
    second_tick = await h["workflow"].process_due_sessions()
    assert second_tick == []

    release.set()
    out = await worker_task
    await _drain(h)
    assert out[0]["manual_status"] == "delivered"
    h["trakt"].sync_history.assert_awaited_once()


@pytest.mark.asyncio
async def test_m18_and_m19_and_m31_restart_restore_catchup_stale_and_legacy(tmp_path):
    # M18: restart before threshold preserves elapsed progress
    h = _make_harness(tmp_path)
    start = await h["workflow"].scrobble(
        ManualScrobbleRequest(
            action="start",
            manual_mode="timed",
            media_type="movie",
            title="Restart Film",
            duration_minutes=100,
            ids={"tmdb": 9200},
        ),
        "owner",
    )
    await _drain(h)
    started_ts = h["clock"]()
    h["clock"].advance(40 * 60)
    h["mono"].advance(40 * 60)
    restored = PlaybackManager(clock=h["clock"], monotonic=h["mono"], state_path=h["state_path"])
    sess = restored.sessions[start["session_key"]]
    assert sess["manual_playback"]["reason_code"] == "restored_in_progress"
    assert restored.manual_elapsed_ms(sess, h["clock"]()) == pytest.approx(40 * 60_000, abs=1000)

    # M19a: bounded catch-up within 30m overdue
    h["clock"].advance(60 * 60)  # total 100m -> 10m overdue (<= 30m)
    catchup = PlaybackManager(clock=h["clock"], monotonic=h["mono"], state_path=h["state_path"])
    cs = catchup.sessions[start["session_key"]]
    assert cs["manual_playback"]["status"] == "completion_due"
    assert cs["manual_playback"]["reason_code"] == "restart_catchup_bounded"

    # M19b: stale overdue (> 30m) requires confirmation
    h["clock"].advance(40 * 60)  # total 140m -> 50m overdue (> 30m)
    stale = PlaybackManager(clock=h["clock"], monotonic=h["mono"], state_path=h["state_path"])
    ss = stale.sessions[start["session_key"]]
    assert ss["manual_playback"]["status"] == "confirmation_required"
    assert ss["manual_playback"]["reason_code"] == "restart_stale_confirmation_required"

    # M19c: clock regression requires confirmation
    clk_back = FakeClock(started_ts - 3600)
    regressed = PlaybackManager(clock=clk_back, monotonic=h["mono"], state_path=h["state_path"])
    rs = regressed.sessions[start["session_key"]]
    assert rs["manual_playback"]["status"] == "confirmation_required"
    assert rs["manual_playback"]["reason_code"] == "clock_discontinuity_confirmation_required"

    # M31: legacy v1/v2 stuck Web Dashboard session loads as legacy_stuck, never auto-completes
    legacy_path = tmp_path / "legacy_sessions.json"
    legacy_path.write_text(
        json.dumps(
            {
                "version": 2,
                "sessions": [
                    {
                        "key": "legacy-key",
                        "title": "The Debut (2026)",
                        "username": "owner",
                        "player": "Web Dashboard",
                        "device": "",
                        "media_type": "movie",
                        "state": "playing",
                        "progress": 1.0,
                        "updated_at": h["clock"](),
                        "media": {
                            "event": "media.play",
                            "username": "owner",
                            "media_type": "movie",
                            "title": "The Debut",
                            "year": 2026,
                            "progress": 1.0,
                            "player": "Web Dashboard",
                            "server_type": "plex",
                            "ids": {"tmdb": 55555},
                        },
                    }
                ],
                "completion_claims": [],
            }
        ),
        encoding="utf-8",
    )
    leg_mgr = PlaybackManager(clock=h["clock"], state_path=legacy_path)
    leg_sess = leg_mgr.sessions["legacy-key"]
    assert leg_sess["manual_playback"]["status"] == "legacy_stuck"
    assert leg_mgr.get_due_manual_sessions(h["clock"]()) == []
    h["playback"] = leg_mgr
    h["workflow"].playback_mgr = leg_mgr
    unconfirmed = await h["workflow"].finish_session(
        ManualSessionFinishRequest(session_key="legacy-key", generation=leg_sess["_generation"], confirm_stale=False),
        "owner",
    )
    assert unconfirmed["status"] == "confirmation_required"


@pytest.mark.asyncio
async def test_m20_and_m30_incognito_blocks_and_diagnostics_redact(tmp_path):
    h = _make_harness(tmp_path)
    # Ordinary session
    await h["workflow"].scrobble(
        ManualScrobbleRequest(
            action="start",
            manual_mode="timed",
            media_type="movie",
            title="Public Title SecretCheck",
            duration_minutes=100,
            ids={"tmdb": 111},
        ),
        "alice_public",
    )
    await _drain(h)

    diag_before = h["playback"].manual_playback_diagnostics()
    serialized_before = json.dumps(diag_before)
    assert "Public Title SecretCheck" not in serialized_before
    assert "alice_public" not in serialized_before
    assert diag_before["schema_version"] == 3
    assert diag_before["active_manual_counts"]["timed"] == 1

    # Activate Incognito pause and try protected viewing
    h["incognito"].activate_pause("global")
    blocked = await h["workflow"].scrobble(
        ManualScrobbleRequest(
            action="start",
            manual_mode="timed",
            media_type="movie",
            title="Hidden Private Film",
            duration_minutes=100,
            ids={"tmdb": 222},
        ),
        "alice_private",
    )
    assert blocked["status"] == "skipped"
    assert blocked["reason_code"] == "blocked_privacy"

    diag_during = h["playback"].manual_playback_diagnostics()
    serialized_during = json.dumps(diag_during)
    assert "Public Title SecretCheck" not in serialized_during
    assert "Hidden Private Film" not in serialized_during
    assert "alice_public" not in serialized_during
    assert "alice_private" not in serialized_during
    assert diag_during["schema_version"] == 3
    assert diag_during["active_manual_counts"]["timed"] == 0

    # Advance past threshold while Incognito is active -> blocked_privacy, zero tracker writes
    h["clock"].advance(95 * 60)
    h["mono"].advance(95 * 60)
    out = await h["workflow"].process_due_sessions()
    assert out[0]["status"] == "blocked_privacy"
    h["trakt"].sync_history.assert_not_awaited()
    h["simkl"].sync_history.assert_not_awaited()


@pytest.mark.asyncio
async def test_m21_tracker_disabled_after_start_respected(tmp_path):
    h = _make_harness(tmp_path)
    await h["workflow"].scrobble(
        ManualScrobbleRequest(
            action="start",
            manual_mode="timed",
            media_type="movie",
            title="Paused Tracker Film",
            duration_minutes=100,
            ids={"tmdb": 9300},
            trackers=["trakt", "simkl"],
        ),
        "owner",
    )
    await _drain(h)
    h["tracker_enabled"]["simkl"] = False
    h["clock"].advance(90 * 60)
    h["mono"].advance(90 * 60)
    out = await h["workflow"].process_due_sessions()
    await _drain(h)
    assert out[0]["destination_outcomes"]["trakt"]["status"] == "delivered"
    assert out[0]["destination_outcomes"]["simkl"]["status"] == "skipped"
    h["simkl"].sync_history.assert_not_awaited()


@pytest.mark.asyncio
async def test_m22_and_m23_distinct_generations_and_deliberate_rewatch(tmp_path):
    h = _make_harness(tmp_path)
    s1 = await h["workflow"].scrobble(
        ManualScrobbleRequest(
            action="start",
            manual_mode="timed",
            media_type="movie",
            title="Rewatch Film",
            duration_minutes=100,
            ids={"tmdb": 9400},
            trackers=["trakt"],
        ),
        "owner",
    )
    await _drain(h)
    h["clock"].advance(90 * 60)
    h["mono"].advance(90 * 60)
    await h["workflow"].process_due_sessions()
    await _drain(h)

    s2 = await h["workflow"].scrobble(
        ManualScrobbleRequest(
            action="start",
            manual_mode="timed",
            media_type="movie",
            title="Rewatch Film",
            duration_minutes=100,
            ids={"tmdb": 9400},
            trackers=["trakt"],
        ),
        "owner",
    )
    await _drain(h)
    assert s1["generation"] != s2["generation"]
    assert s1["session_key"] != s2["session_key"]
    h["clock"].advance(90 * 60)
    h["mono"].advance(90 * 60)
    await h["workflow"].process_due_sessions()
    await _drain(h)
    assert h["trakt"].sync_history.await_count == 2


@pytest.mark.asyncio
async def test_m24_and_m25_and_m26_native_overlap_holds_manual_without_affecting_plex(tmp_path):
    h = _make_harness(tmp_path)
    start = await h["workflow"].scrobble(
        ManualScrobbleRequest(
            action="start",
            manual_mode="timed",
            media_type="movie",
            title="Overlap Movie",
            year=2026,
            duration_minutes=100,
            ids={"tmdb": 9500, "imdb": "tt0009500"},
            trackers=["trakt"],
        ),
        "owner",
    )
    await _drain(h)

    # Same owner + canonical item starts native Plex playback -> manual held.
    plex_media = ParsedMedia(
        event="media.play",
        username="owner",
        media_type="movie",
        title="Overlap Movie",
        year=2026,
        server_type="plex",
        rating_key="999",
        ids={"tmdb": 9500, "imdb": "tt0009500"},
        raw_payload={"Server": {"uuid": "srv-1"}, "Account": {"id": "1"}, "Player": {"uuid": "dev-1"}},
    )
    plex_media._live_webhook = True
    h["playback"].update_playback(plex_media, state="playing")
    held = h["playback"].sessions[start["session_key"]]
    assert held["manual_playback"]["status"] == "superseded_by_native"
    assert held["manual_playback"]["auto_complete"] is False

    # M25: native Plex session without measured progress stays unknown (timer never fills it).
    active = {s["key"]: s for s in h["playback"].get_active_sessions()}
    plex_key = h["playback"]._get_key(plex_media)
    assert active[plex_key]["progress_available"] is False
    assert active[plex_key]["progress_state"] == "unknown"

    h["clock"].advance(95 * 60)
    h["mono"].advance(95 * 60)
    assert await h["workflow"].process_due_sessions() == []
    h["trakt"].sync_history.assert_not_awaited()


@pytest.mark.asyncio
async def test_m28_and_m29_ssr_card_labels_and_runtime_worker_wake(runtime, offline_tracker_profile, monkeypatch):
    # M29: SSR active playback card renders manual estimated label distinct from native streaming
    view = ActivePlaybackCardView.from_raw(
        [
            {
                "key": "k1",
                "generation": "g1",
                "state": "playing",
                "username": "owner",
                "title": "Sample Manual (2026)",
                "progress": 42.0,
                "progress_available": True,
                "progress_estimated": True,
                "is_manual": True,
                "manual_mode": "timed",
                "manual_status": "playing",
                "runtime_ms": 6_000_000,
                "elapsed_ms": 2_520_000,
                "threshold_percent": 90.0,
                "selected_trackers": ["trakt", "simkl"],
                "cowatch_intended": False,
                "remaining_str": "58m left",
            }
        ],
        None,
        is_admin=True,
    )
    html = render_active_playback_card(view)
    assert "Manual Playback — Timed" in html
    assert "Manual playback — estimated progress" in html
    assert "Currently Streaming" not in html
    assert "stream-manual-pause-btn" in html
    assert "stream-manual-finish-btn" in html
    assert "stream-manual-cancel-btn" in html

    # M28: HTTP route auth gates & runtime early wake
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "route-secret")
    async with make_async_test_client(runtime.app) as client:
        for path in (
            "/api/scrobble/manual/pause",
            "/api/scrobble/manual/resume",
            "/api/scrobble/manual/cancel",
            "/api/scrobble/manual/finish",
        ):
            r = await client.post(path, json={"session_key": "x", "generation": "y"})
            assert r.status_code == 401

        client.cookies.set("admin_token", "route-secret")
        monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
        monkeypatch.setattr(runtime.trakt, "scrobble_start", AsyncMock(return_value={"action": "start"}))
        runtime.settings_mgr.update_rules_settings({"min_duration_seconds": 0})
        res = await client.post(
            "/api/scrobble/manual",
            json={
                "action": "start",
                "manual_mode": "timed",
                "media_type": "movie",
                "title": "Wake Test",
                "duration_ms": 10_000,
                "ids": {"tmdb": 7777},
                "trackers": ["trakt"],
            },
        )
        assert res.status_code == 200
        assert res.json()["status"] == "success"
        assert runtime._next_heartbeat_sleep_seconds() <= 10.0

    # Verify RecoveryDiagnostics includes sanitized manual_playback block
    bundle = runtime._recovery_diagnostics().diagnostic_bundle()
    assert "manual_playback" in bundle
    assert bundle["manual_playback"]["schema_version"] == 3
    assert "Wake Test" not in json.dumps(bundle["manual_playback"])


@pytest.mark.asyncio
async def test_m32_restore_hold_blocks_due_manual_claims(tmp_path):
    h = _make_harness(tmp_path)
    await h["workflow"].scrobble(
        ManualScrobbleRequest(
            action="start",
            manual_mode="timed",
            media_type="movie",
            title="Restore Hold Film",
            duration_minutes=100,
            ids={"tmdb": 9800},
        ),
        "owner",
    )
    await _drain(h)
    h["clock"].advance(95 * 60)
    h["mono"].advance(95 * 60)
    h["queue"].hold_claims_until_restored("deadbeef")
    try:
        assert await h["workflow"].process_due_sessions() == []
        h["trakt"].sync_history.assert_not_awaited()
    finally:
        h["queue"].finish_restore_hold()
    out = await h["workflow"].process_due_sessions()
    await _drain(h)
    assert len(out) == 1
    assert out[0]["manual_status"] == "delivered"


@pytest.mark.asyncio
async def test_review_high1_incognito_enabled_during_runtime_lookup_blocks_session_and_activity(tmp_path):
    h = _make_harness(tmp_path)
    lookup_started = asyncio.Event()
    release_lookup = asyncio.Event()

    async def slow_movie_details(_trakt_id: Any) -> dict[str, Any]:
        lookup_started.set()
        await release_lookup.wait()
        return {
            "title": "Private Lookup Film",
            "year": 2026,
            "runtime": 95,
            "ids": {"trakt": 4441, "tmdb": 8881},
        }

    h["trakt"].get_movie_details.side_effect = slow_movie_details
    start_task = asyncio.create_task(
        h["workflow"].scrobble(
            ManualScrobbleRequest(
                action="start",
                manual_mode="timed",
                media_type="movie",
                title="Private Lookup Film",
                year=2026,
                ids={"trakt": 4441},
                trackers=["trakt"],
            ),
            "owner",
        )
    )
    await lookup_started.wait()
    h["incognito"].activate_pause("global")
    release_lookup.set()

    res = await start_task
    await _drain(h)
    assert res["status"] == "skipped"
    assert res["reason_code"] == "blocked_privacy"
    assert h["playback"].sessions == {}
    assert h["activity_events"] == []
    h["trakt"].scrobble_start.assert_not_awaited()
    assert not h["state_path"].exists() or "Private Lookup Film" not in h["state_path"].read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_review_high2_episode_enrichment_keeps_show_and_episode_ids_separate(tmp_path):
    h = _make_harness(tmp_path)
    h["trakt"].lookup_by_external_id.return_value = [
        {
            "type": "show",
            "show": {
                "title": "Severance",
                "year": 2022,
                "ids": {"trakt": 1001, "tmdb": 95396, "tvdb": 371980, "imdb": "tt11280740"},
            },
        }
    ]
    h["trakt"].get_episode_details.return_value = {
        "season": 2,
        "number": 1,
        "title": "Hello, Ms. Cobel",
        "runtime": 50,
        "ids": {"trakt": 999001, "tmdb": 555001, "tvdb": 777001},
    }
    res = await h["workflow"].scrobble(
        ManualScrobbleRequest(
            action="start",
            manual_mode="timed",
            media_type="episode",
            show_title="Severance",
            show_year=2022,
            title="Hello, Ms. Cobel",
            season=2,
            episode=1,
            show_ids={"tmdb": 95396},
            trackers=["trakt", "simkl"],
        ),
        "owner",
    )
    await _drain(h)
    assert res["status"] == "success"
    stored_media = h["playback"].sessions[res["session_key"]]["parsed_media"]
    assert stored_media.show_ids == {"tmdb": 95396, "trakt": 1001, "tvdb": 371980, "imdb": "tt11280740"}
    assert stored_media.ids == {"trakt": 999001, "tmdb": 555001, "tvdb": 777001}
    assert stored_media.ids_scope == "episode"

    trakt_start_media = h["trakt"].scrobble_start.await_args.args[0]
    trakt_start_payload = (
        trakt_start_media.to_trakt_scrobble_payload()
        if isinstance(trakt_start_media, ParsedMedia)
        else trakt_start_media
    )
    assert trakt_start_payload["show"]["ids"]["trakt"] == 1001
    assert trakt_start_payload["show"]["ids"]["trakt"] != 999001
    assert trakt_start_payload["episode"]["ids"]["trakt"] == 999001

    simkl_start_media = h["simkl"].scrobble_start.await_args.args[0]
    assert simkl_start_media.show_ids["trakt"] == 1001
    assert simkl_start_media.ids["trakt"] == 999001

    h["clock"].advance(45 * 60)
    h["mono"].advance(45 * 60)
    await h["workflow"].process_due_sessions()
    await _drain(h)

    trakt_history_payload = h["trakt"].sync_history.await_args.args[0]
    assert trakt_history_payload["shows"][0]["ids"]["trakt"] == 1001
    assert trakt_history_payload["shows"][0]["ids"]["tmdb"] == 95396
    simkl_history_media = h["simkl"].sync_history.await_args.args[0]
    assert simkl_history_media.show_ids["trakt"] == 1001
    assert simkl_history_media.ids["trakt"] == 999001


@pytest.mark.asyncio
async def test_review_high3_revalidates_pause_and_raised_threshold_before_automatic_claim(tmp_path):
    # Case A: pausing second due session while first tracker write is pending prevents second write
    h = _make_harness(tmp_path)
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    synced_titles: list[str] = []

    async def slow_sync(payload: dict[str, Any]) -> dict[str, Any]:
        synced_titles.append(payload["movies"][0]["title"])
        if len(synced_titles) == 1:
            first_started.set()
            await release_first.wait()
        return {"added": {"movies": 1}}

    h["trakt"].sync_history.side_effect = slow_sync
    s1 = await h["workflow"].scrobble(
        ManualScrobbleRequest(
            action="start",
            manual_mode="timed",
            media_type="movie",
            title="Due First",
            duration_minutes=100,
            ids={"tmdb": 3101},
            trackers=["trakt"],
        ),
        "owner",
    )
    s2 = await h["workflow"].scrobble(
        ManualScrobbleRequest(
            action="start",
            manual_mode="timed",
            media_type="movie",
            title="Due Second",
            duration_minutes=100,
            ids={"tmdb": 3102},
            trackers=["trakt"],
        ),
        "owner",
    )
    await _drain(h)
    h["clock"].advance(95 * 60)
    h["mono"].advance(95 * 60)

    worker_task = asyncio.create_task(h["workflow"].process_due_sessions())
    await first_started.wait()
    pause_res = await h["workflow"].pause_session(
        ManualSessionControlRequest(session_key=s2["session_key"], generation=s2["generation"]), "owner"
    )
    assert pause_res["status"] == "paused"
    release_first.set()
    outcomes = await worker_task
    await _drain(h)
    assert len(outcomes) == 1
    assert outcomes[0]["session_key"] == s1["session_key"]
    assert synced_titles == ["Due First"]
    assert s2["session_key"] in h["playback"].sessions
    assert h["playback"].sessions[s2["session_key"]]["manual_playback"]["status"] == "paused"

    # Case B: restart catch-up at 81% after episode threshold rises 80% -> 90% waits until 90%
    ep_tmp = tmp_path / "ep_threshold"
    ep_tmp.mkdir()
    eh = _make_harness(ep_tmp, episode_threshold=80.0)
    ep_start = await eh["workflow"].scrobble(
        ManualScrobbleRequest(
            action="start",
            manual_mode="timed",
            media_type="episode",
            show_title="Threshold Show",
            title="Ep 1",
            season=1,
            episode=1,
            duration_minutes=100,
            show_ids={"tmdb": 3200},
            trackers=["trakt"],
        ),
        "owner",
    )
    await _drain(eh)
    eh["clock"].advance(81 * 60)
    eh["mono"].advance(81 * 60)
    restored = PlaybackManager(
        clock=eh["clock"],
        monotonic=eh["mono"],
        state_path=eh["state_path"],
        visibility_guard=eh["incognito"].allows_active_playback,
        finished_visibility_guard=eh["incognito"].allows_finished_playback,
    )
    assert restored.sessions[ep_start["session_key"]]["manual_playback"]["status"] == "completion_due"
    eh["playback"] = restored
    eh["workflow"].playback_mgr = restored
    eh["settings"].update_rules_settings({"scrobble_threshold": 90.0})

    assert await eh["workflow"].process_due_sessions() == []
    eh["trakt"].sync_history.assert_not_awaited()
    assert restored.sessions[ep_start["session_key"]]["manual_playback"]["status"] == "playing"

    eh["clock"].advance(9 * 60)
    eh["mono"].advance(9 * 60)
    final_out = await eh["workflow"].process_due_sessions()
    await _drain(eh)
    assert len(final_out) == 1
    assert final_out[0]["manual_status"] == "delivered"
    eh["trakt"].sync_history.assert_awaited_once()


@pytest.mark.asyncio
async def test_review_high4_interrupted_claim_restores_uncertain_with_safe_resolution(tmp_path):
    h = _make_harness(tmp_path)
    start = await h["workflow"].scrobble(
        ManualScrobbleRequest(
            action="start",
            manual_mode="timed",
            media_type="movie",
            title="Interrupted Film",
            duration_minutes=100,
            ids={"tmdb": 4101},
            trackers=["trakt"],
        ),
        "owner",
    )
    await _drain(h)
    key, gen = start["session_key"], start["generation"]
    claimed, claim_state = h["playback"].claim_manual_completion(key, gen, reason_code="threshold_reached")
    assert claimed is not None and claim_state == "claimed"

    # Simulate restart after claim persisted
    restored = PlaybackManager(
        clock=h["clock"],
        monotonic=h["mono"],
        state_path=h["state_path"],
        visibility_guard=h["incognito"].allows_active_playback,
        finished_visibility_guard=h["incognito"].allows_finished_playback,
    )
    rs = restored.sessions[key]
    assert rs["manual_playback"]["status"] == "uncertain"
    assert rs["manual_playback"]["reason_code"] == "completion_interrupted_restart"
    assert rs["manual_playback"]["completion_interrupted"] is True
    assert restored.manual_playback_diagnostics()["active_manual_counts"]["uncertain"] == 1
    h["playback"] = restored
    h["workflow"].playback_mgr = restored

    assert await h["workflow"].process_due_sessions() == []
    h["trakt"].sync_history.assert_not_awaited()

    pause_res = await h["workflow"].pause_session(ManualSessionControlRequest(session_key=key, generation=gen), "owner")
    assert pause_res["status"] == "confirmation_required"
    assert pause_res["manual_status"] == "uncertain"

    resume_res = await h["workflow"].resume_session(
        ManualSessionControlRequest(session_key=key, generation=gen), "owner"
    )
    assert resume_res["status"] == "confirmation_required"
    assert resume_res["manual_status"] == "uncertain"

    unconfirmed_finish = await h["workflow"].finish_session(
        ManualSessionFinishRequest(session_key=key, generation=gen, confirm_stale=False), "owner"
    )
    assert unconfirmed_finish["status"] == "confirmation_required"
    assert unconfirmed_finish["manual_status"] == "uncertain"
    h["trakt"].sync_history.assert_not_awaited()

    unconfirmed_watched = await h["workflow"].scrobble(
        ManualScrobbleRequest(
            action="watched",
            media_type="movie",
            title="Interrupted Film",
            ids={"tmdb": 4101},
            manual_session_key=key,
            manual_generation=gen,
        ),
        "owner",
    )
    assert unconfirmed_watched["status"] == "confirmation_required"
    h["trakt"].sync_history.assert_not_awaited()

    # Cancel dismisses locally without sending stop/pause/history calls
    cancel_res = await h["workflow"].cancel_session(
        ManualSessionControlRequest(session_key=key, generation=gen), "owner"
    )
    assert cancel_res["status"] == "cancelled"
    assert cancel_res["manual_status"] == "uncertain"
    assert key not in restored.sessions
    h["trakt"].scrobble_stop.assert_not_awaited()
    h["trakt"].scrobble_pause.assert_not_awaited()
    h["trakt"].sync_history.assert_not_awaited()

    # Second interrupted session explicitly confirmed via finish(confirm_stale=True) retries once
    h2 = _make_harness(tmp_path / "retry_case")
    s2 = await h2["workflow"].scrobble(
        ManualScrobbleRequest(
            action="start",
            manual_mode="timed",
            media_type="movie",
            title="Retry Interrupted Film",
            duration_minutes=100,
            ids={"tmdb": 4102},
            trackers=["trakt"],
        ),
        "owner",
    )
    await _drain(h2)
    h2["playback"].claim_manual_completion(s2["session_key"], s2["generation"], reason_code="threshold_reached")
    restored2 = PlaybackManager(
        clock=h2["clock"],
        monotonic=h2["mono"],
        state_path=h2["state_path"],
        visibility_guard=h2["incognito"].allows_active_playback,
        finished_visibility_guard=h2["incognito"].allows_finished_playback,
    )
    h2["playback"] = restored2
    h2["workflow"].playback_mgr = restored2
    finished = await h2["workflow"].finish_session(
        ManualSessionFinishRequest(session_key=s2["session_key"], generation=s2["generation"], confirm_stale=True),
        "owner",
    )
    await _drain(h2)
    assert finished["manual_status"] == "delivered"
    h2["trakt"].sync_history.assert_awaited_once()


@pytest.mark.asyncio
async def test_review_high5_unconfirmed_204_and_empty_simkl_never_report_delivered_or_notify(tmp_path):
    h = _make_harness(tmp_path, cowatch_user="partner")
    h["trakt"].sync_history.return_value = {"status": 204}
    h["simkl"].sync_history.return_value = {"status": "success", "data": "", "item_confirmed": None}
    h["partner"].sync_history.return_value = {"status": 204}

    await h["workflow"].scrobble(
        ManualScrobbleRequest(
            action="start",
            manual_mode="timed",
            media_type="movie",
            title="Unconfirmed 204 Film",
            duration_minutes=100,
            ids={"tmdb": 5101},
            trackers=["trakt", "simkl"],
            cowatch=True,
        ),
        "owner",
    )
    await _drain(h)
    h["notifier"].dispatch.reset_mock()
    h["clock"].advance(95 * 60)
    h["mono"].advance(95 * 60)
    out = await h["workflow"].process_due_sessions()
    await _drain(h)

    assert len(out) == 1
    assert out[0]["manual_status"] == "uncertain"
    assert out[0]["cowatch_synced"] is False
    for dest in ("trakt", "simkl", "cowatch"):
        assert out[0]["destination_outcomes"][dest]["status"] == "uncertain"
        assert out[0]["destination_outcomes"][dest]["item_confirmed"] is False
        assert out[0]["destination_outcomes"][dest]["retry_disposition"] == "manual_only"
    assert h["queue"].get_pending_count() == 0
    h["notifier"].dispatch.assert_not_awaited()

    # Legacy dispatch_manual_scrobble default remains compatible when require_item_confirmation=False
    legacy_media = ParsedMedia(
        event="manual.scrobble",
        username="owner",
        media_type="movie",
        title="Legacy Compat Film",
        ids={"tmdb": 5102},
    )
    legacy_res = await h["multi"].dispatch_manual_scrobble(legacy_media, h["trakt"], ["trakt", "simkl"])
    assert legacy_res["synced_trackers"] == ["trakt", "simkl"]


@pytest.mark.asyncio
async def test_review_medium6_live_cowatch_override_exclude_and_include_honored_at_completion(tmp_path):
    from app.routes.household import CowatchSessionOverrideRequest, HouseholdHandlers

    h = _make_harness(tmp_path, cowatch_user="partner")
    handlers = HouseholdHandlers(
        config=h["cfg"],
        cowatch_mgr=Mock(),
        household_mgr=Mock(),
        user_mgr=h["user_mgr"],
        multi_tracker=h["multi"],
        playback_mgr=h["playback"],
        queue_mgr=h["queue"],
        sonarr=Mock(),
        demo_mgr=Mock(),
        is_admin_request=lambda _req: True,
        mask_username=lambda u: u,
        is_temporary_error=lambda _res: False,
    )

    # Start with cowatch=True, then override to exclude
    s1 = await h["workflow"].scrobble(
        ManualScrobbleRequest(
            action="start",
            manual_mode="timed",
            media_type="movie",
            title="Opt Out Movie",
            duration_minutes=100,
            ids={"tmdb": 6101},
            trackers=["trakt"],
            cowatch=True,
        ),
        "owner",
    )
    await _drain(h)
    ov_excl = handlers.set_cowatch_session_override(
        CowatchSessionOverrideRequest(session_key=s1["session_key"], mode="exclude"),
        None,  # type: ignore[arg-type]
    )
    assert ov_excl["cowatch_effective"] is False
    active_after_excl = h["playback"].get_active_sessions()
    assert active_after_excl[0]["cowatch_intended"] is False

    h["clock"].advance(95 * 60)
    h["mono"].advance(95 * 60)
    out1 = await h["workflow"].process_due_sessions()
    await _drain(h)
    assert out1[0]["cowatch_synced"] is False
    assert "cowatch" not in out1[0]["destination_outcomes"]
    h["partner"].sync_history.assert_not_awaited()

    # Start solo, then override to include -> partner receives history on completion
    s2 = await h["workflow"].scrobble(
        ManualScrobbleRequest(
            action="start",
            manual_mode="timed",
            media_type="movie",
            title="Opt In Movie",
            duration_minutes=100,
            ids={"tmdb": 6102},
            trackers=["trakt"],
            cowatch=False,
        ),
        "owner",
    )
    await _drain(h)
    ov_incl = handlers.set_cowatch_session_override(
        CowatchSessionOverrideRequest(session_key=s2["session_key"], mode="include"),
        None,  # type: ignore[arg-type]
    )
    assert ov_incl["cowatch_effective"] is True
    h["clock"].advance(95 * 60)
    h["mono"].advance(95 * 60)
    out2 = await h["workflow"].process_due_sessions()
    await _drain(h)
    assert out2[0]["cowatch_synced"] is True
    h["partner"].sync_history.assert_awaited_once()


def test_review_medium7_ssr_active_playback_renders_controls_for_secondary_manual_sessions():
    sessions = [
        {
            "key": "native-1",
            "state": "playing",
            "username": "owner",
            "title": "Native Stream",
            "progress": 25.0,
            "progress_available": True,
            "is_manual": False,
            "trakt_url": "https://trakt.tv/movies/native",
        },
        {
            "key": "manual-timed-2",
            "generation": "gen-timed",
            "state": "playing",
            "username": "owner",
            "title": "Hidden Timer Film",
            "progress": 50.0,
            "progress_available": True,
            "is_manual": True,
            "manual_mode": "timed",
            "manual_status": "playing",
            "runtime_ms": 6_000_000,
            "remaining_str": "50m left",
            "trakt_url": "https://trakt.tv/movies/timer",
        },
        {
            "key": "manual-uncertain-3",
            "generation": "gen-unc",
            "state": "paused",
            "username": "owner",
            "title": "Interrupted Timer Film",
            "progress": 90.0,
            "progress_available": True,
            "is_manual": True,
            "manual_mode": "timed",
            "manual_status": "uncertain",
            "runtime_ms": 6_000_000,
            "remaining_str": "Completion interrupted — check history",
            "trakt_url": "https://trakt.tv/movies/interrupted",
        },
    ]
    admin_html = render_active_playback_card(ActivePlaybackCardView.from_raw(sessions, None, is_admin=True))
    assert "Hidden Timer Film" in admin_html
    assert "Interrupted Timer Film" in admin_html
    assert "Manual Playback — Completion Interrupted" in admin_html
    assert 'data-manual-action="pause"' in admin_html
    assert 'data-session-key="manual-timed-2"' in admin_html
    assert 'data-session-key="manual-uncertain-3"' in admin_html
    assert "Dismiss" in admin_html

    public_html = render_active_playback_card(ActivePlaybackCardView.from_raw(sessions, None, is_admin=False))
    assert "Hidden Timer Film" in public_html
    assert "data-manual-action=" not in public_html


@pytest.mark.asyncio
async def test_rereview_queued_trakt_retry_requires_item_confirmation(tmp_path: Path):
    from app.services.queue_manager import process_queue

    h = _make_harness(tmp_path)
    h["trakt"].sync_history.return_value = {"status": "error", "code": 429, "error": "rate limited"}
    await h["workflow"].scrobble(
        ManualScrobbleRequest(
            action="start",
            manual_mode="timed",
            media_type="movie",
            title="Queued Unconfirmed Trakt",
            duration_minutes=100,
            ids={"tmdb": 7101},
            trackers=["trakt"],
        ),
        "owner",
    )
    await _drain(h)
    h["clock"].advance(95 * 60)
    h["mono"].advance(95 * 60)
    out = await h["workflow"].process_due_sessions()
    await _drain(h)
    assert out[0]["manual_status"] == "completed_pending_delivery"

    queued = h["queue"].get_item(1)
    assert queued is not None and queued["status"] == "pending"

    # Retry returns HTTP 429 without an "error" key -> must stay pending, not fail as unconfirmed 2xx.
    h["trakt"].sync_history.return_value = {"status": 429}
    res_429 = await process_queue(
        h["trakt"],
        h["queue"],
        eligibility_policy=h["multi"].eligibility,
    )
    assert res_429["succeeded"] == 0
    assert res_429["failed"] == 1
    item_mid = h["queue"].get_item(1)
    assert item_mid is not None and item_mid["status"] == "pending"
    assert "without confirming" not in item_mid["last_error"].lower()

    # Retry returns HTTP 204 / empty 2xx without item confirmation -> must fail, not complete.
    h["trakt"].sync_history.return_value = {"status": 204, "action": "success"}
    res = await process_queue(
        h["trakt"],
        h["queue"],
        eligibility_policy=h["multi"].eligibility,
    )
    assert res["succeeded"] == 0
    assert res["failed"] == 1
    item_after = h["queue"].get_item(1)
    assert item_after is not None and item_after["status"] == "failed"
    assert "without confirming" in item_after["last_error"].lower()


@pytest.mark.asyncio
async def test_rereview_queued_simkl_retry_requires_item_confirmation(tmp_path: Path):
    from app.services.queue_manager import process_queue

    h = _make_harness(tmp_path)
    h["simkl"].is_authenticated.return_value = True
    h["simkl"].sync_history.return_value = {"status": "error", "code": 429, "error": "rate limited"}
    await h["workflow"].scrobble(
        ManualScrobbleRequest(
            action="start",
            manual_mode="timed",
            media_type="movie",
            title="Queued Unconfirmed Simkl",
            duration_minutes=100,
            ids={"tmdb": 7102},
            trackers=["simkl"],
        ),
        "owner",
    )
    await _drain(h)
    h["clock"].advance(95 * 60)
    h["mono"].advance(95 * 60)
    out = await h["workflow"].process_due_sessions()
    await _drain(h)
    assert out[0]["manual_status"] == "completed_pending_delivery"

    queued = h["queue"].get_item(1)
    assert queued is not None and queued["status"] == "pending"

    # Retry returns 2xx without item_confirmed=True -> must fail, not complete.
    h["simkl"].sync_history.return_value = {"status": "success", "code": 200, "item_confirmed": False}
    res = await process_queue(
        h["trakt"],
        h["queue"],
        simkl_client=h["simkl"],
        eligibility_policy=h["multi"].eligibility,
    )
    assert res["succeeded"] == 0
    assert res["failed"] == 1
    item_after = h["queue"].get_item(1)
    assert item_after is not None and item_after["status"] == "failed"
    assert "without confirming" in item_after["last_error"].lower()


@pytest.mark.asyncio
async def test_rereview_episode_runtime_cache_key_includes_episode_ids():
    trakt = Mock()
    trakt.get_episode_details = AsyncMock(
        return_value={
            "season": 1,
            "number": 2,
            "title": "Ep Two",
            "runtime": 45,
            "ids": {"trakt": 5002, "tmdb": 8002},
        }
    )
    resolver = ManualRuntimeResolver(trakt=trakt, tmdb=None, clock=FakeClock())

    good_media = ParsedMedia(
        event="media.play",
        username="owner",
        media_type="episode",
        title="Ep Two",
        show_title="Cached Show",
        show_year=2024,
        season=1,
        episode=2,
        ids={"trakt": 5002},
        show_ids={"trakt": 900},
        ids_scope="episode",
    )
    res_ok = await resolver.resolve(good_media)
    assert res_ok.duration_ms == 45 * 60_000

    # Conflicting episode ID for the same show/season/episode must NOT hit the warm cache and succeed.
    bad_media = good_media.model_copy(update={"ids": {"trakt": 9999}})
    res_bad = await resolver.resolve(bad_media)
    assert res_bad.duration_ms is None
    assert res_bad.reason_code == "runtime_identity_mismatch"


@pytest.mark.asyncio
async def test_rereview_tmdb_episode_lookup_rejects_conflicting_episode_id():
    tmdb = Mock()
    tmdb.is_configured.return_value = True
    tmdb.get_episode_details = AsyncMock(
        return_value={
            "id": 4444,
            "season_number": 1,
            "episode_number": 3,
            "name": "Returned Ep",
            "runtime": 42,
        }
    )
    resolver = ManualRuntimeResolver(trakt=None, tmdb=tmdb, clock=FakeClock())

    media = ParsedMedia(
        event="media.play",
        username="owner",
        media_type="episode",
        title="Expected Ep",
        show_title="TMDb Show",
        show_year=2024,
        season=1,
        episode=3,
        ids={"tmdb": 7777},
        show_ids={"tmdb": 321},
        ids_scope="episode",
    )
    res = await resolver.resolve(media)
    assert res.duration_ms is None
    assert res.reason_code == "runtime_identity_mismatch"


@pytest.mark.asyncio
async def test_rereview_finish_session_checks_saved_viewing_for_started_at(tmp_path: Path):
    h = _make_harness(tmp_path)
    started = await h["workflow"].scrobble(
        ManualScrobbleRequest(
            action="start",
            manual_mode="timed",
            media_type="movie",
            title="Saved Window Film",
            duration_minutes=100,
            ids={"tmdb": 7201},
            trackers=["trakt"],
        ),
        "owner",
    )
    await _drain(h)

    # Simulate live check passing while saved_viewing rejects start window.
    h["multi"].eligibility.live_viewing = Mock(  # type: ignore[method-assign]
        return_value=Mock(eligible=True, reason="Allowed")
    )
    h["multi"].eligibility.saved_viewing = Mock(  # type: ignore[method-assign]
        return_value=Mock(eligible=False, reason="Incognito held at session start")
    )
    res = await h["workflow"].finish_session(
        ManualSessionFinishRequest(session_key=started["session_key"], generation=started["generation"]),
        "owner",
    )
    assert res["status"] == "skipped"
    assert res["reason_code"] == "incognito_blocked"
    h["trakt"].sync_history.assert_not_awaited()


@pytest.mark.asyncio
async def test_rereview_process_due_superseded_notifies_sse_listeners(tmp_path: Path):
    h = _make_harness(tmp_path)
    notifications: list[tuple[str, str | None]] = []
    h["playback"]._on_change = lambda reason, username: notifications.append((reason, username))

    started = await h["workflow"].scrobble(
        ManualScrobbleRequest(
            action="start",
            manual_mode="timed",
            media_type="movie",
            title="Overlap Notify Film",
            duration_minutes=100,
            ids={"tmdb": 7301},
            trackers=["trakt"],
        ),
        "owner",
    )
    await _drain(h)
    notifications.clear()

    h["clock"].advance(95 * 60)
    h["mono"].advance(95 * 60)
    # Simulate an active native Plex session overlapping without going through reconcile_native_overlap yet.
    native_media = ParsedMedia(
        event="media.play",
        username="owner",
        media_type="movie",
        title="Overlap Notify Film",
        ids={"tmdb": 7301},
        server_type="plex",
        player="Plex",
        rating_key="rk-overlap",
    )
    h["playback"].sessions["plex-overlap"] = {
        "key": "plex-overlap",
        "username": "owner",
        "state": "playing",
        "server_type": "plex",
        "parsed_media": native_media,
        "updated_at": h["clock"](),
        "_native_plex": True,
    }

    out = await h["workflow"].process_due_sessions()
    assert out[0]["status"] == "superseded_by_native"
    assert ("updated", "owner") in notifications
    assert h["playback"].sessions[started["session_key"]]["manual_playback"]["status"] == "superseded_by_native"
