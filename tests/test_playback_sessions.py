"""Focused tests for playback session tracking and completion behavior."""

import json
from unittest.mock import AsyncMock, patch

import pytest

from app.plex_parser import ParsedMedia, parse_plex_webhook
from app.services.playback_manager import PlaybackManager
from tests.helpers import (
    _ensure_servers_enabled_for_tests,  # noqa: F401
    make_async_test_client,
)

pytestmark = pytest.mark.usefixtures("_ensure_servers_enabled_for_tests")


def test_playback_completion_marker_survives_pause_resume():
    pm = PlaybackManager()
    media = ParsedMedia(event="media.play", username="viewer", media_type="movie", title="Example", year=2024)
    pm.update_playback(media, state="playing")
    pm.mark_scrobbled(media)
    assert pm.is_scrobbled(media)

    resumed = media.model_copy(update={"event": "media.resume"})
    pm.update_playback(resumed, state="playing")
    assert pm.is_scrobbled(resumed)
    finished = pm.stop_playback(resumed)
    assert finished["scrobbled"] is True


def test_playback_state_restores_measured_progress_and_completion_claim(tmp_path):
    from app.plex_parser import ParsedMedia

    state_path = tmp_path / "playback_sessions.json"
    raw_payload = {
        "Server": {"uuid": "server-instance"},
        "Account": {"id": "account-id"},
        "Player": {"uuid": "player-id"},
        "token": "must-not-be-persisted",
    }
    playing = ParsedMedia(
        event="media.play",
        username="viewer",
        media_type="movie",
        title="Progress Recovery",
        duration_ms=1_000_000,
        view_offset_ms=250_000,
        progress=25,
        raw_payload=raw_payload,
    )
    first = PlaybackManager(state_path=state_path, clock=lambda: 1_700_000_000.0)
    first.update_playback(playing)
    first.claim_completion(playing.model_copy(update={"event": "media.scrobble", "progress": 90}))

    restored = PlaybackManager(state_path=state_path, clock=lambda: 1_700_000_030.0)
    terminal = playing.model_copy(update={"event": "media.stop", "view_offset_ms": None, "progress": 0})

    recovered = restored.recover_progress(terminal)
    assert recovered.view_offset_ms == 250_000
    assert recovered.progress == 25
    assert restored.claim_completion(terminal.model_copy(update={"event": "media.scrobble", "progress": 90})) is False
    assert "must-not-be-persisted" not in state_path.read_text(encoding="utf-8")


def test_restored_incognito_skip_hides_playback_and_heartbeat(tmp_path):
    from app.services.incognito_manager import IncognitoManager, PlaybackSessionIdentity
    from app.services.incognito_store import IncognitoStore

    now = 1_700_000_000.0

    def clock():
        return now

    incognito = IncognitoManager(IncognitoStore(tmp_path / "incognito.db"), clock=clock)
    options = {
        "clock": clock,
        "state_path": tmp_path / "playback_sessions.json",
        "visibility_guard": incognito.allows_active_playback,
    }
    manager = PlaybackManager(**options)
    playing = ParsedMedia(
        event="media.play",
        server_type="jellyfin",
        username="fixture",
        media_type="movie",
        title="Playback fixture",
        rating_key="item",
        duration_ms=100_000,
        view_offset_ms=10_000,
        raw_payload={
            "ServerId": "server",
            "UserId": "account",
            "PlaySessionId": "session",
            "unrelated": "discard-this-field",
        },
    )
    decision = incognito.decide_viewing(
        PlaybackSessionIdentity("jellyfin", "server", "account", "session", native_item_id="item"),
        owner_id=None,
        started_at=now,
        media_type="movie",
        explicit_start=True,
    )
    manager.update_playback(playing)
    assert manager.get_active_count() == 1
    assert incognito.skip_session(decision.decision_id)
    now += 700
    restored = PlaybackManager(**options)
    assert restored.get_active_count() == 0
    assert not restored.get_heartbeat_candidates()
    assert not restored.admits_active_observation(playing)
    assert "discard-this-field" not in options["state_path"].read_text()

    # Version 1 snapshots omitted the native session identity.
    legacy = json.loads(options["state_path"].read_text())
    legacy["version"] = 1
    legacy["sessions"][0]["media"]["raw_payload"] = {}
    options["state_path"].write_text(json.dumps(legacy))
    restored = PlaybackManager(**options)
    assert restored.get_active_count() == 0
    assert not restored.get_heartbeat_candidates()


def test_playback_interpolation_and_remaining():
    """Verify PlaybackManager real-time progress interpolation and remaining time calculation."""
    pm = PlaybackManager()
    media = ParsedMedia(
        event="media.play",
        username="selits",
        media_type="episode",
        show_title="Lanterns",
        season=1,
        episode=7,
        title="Episode 7",
        duration_ms=3600000,  # 60 minutes
        view_offset_ms=1800000,  # 30 minutes in (50%)
        progress=50.0,
    )

    # 1. Start playback
    pm.update_playback(media, state="playing")
    sessions = pm.get_active_sessions(is_admin=True)
    assert len(sessions) == 1
    s = sessions[0]
    assert s["state"] == "playing"
    assert s["progress"] >= 50.0
    assert "left" in s["remaining_str"]

    # 2. Pause playback
    media_paused = media.model_copy(update={"event": "media.pause", "view_offset_ms": 2700000, "progress": 75.0})
    pm.update_playback(media_paused, state="paused")
    sessions_paused = pm.get_active_sessions(is_admin=True)
    assert sessions_paused[0]["state"] == "paused"
    assert "(paused)" in sessions_paused[0]["remaining_str"]

    # 3. Stop playback
    pm.stop_playback(media_paused)
    assert pm.get_active_count() == 0
    recent = pm.get_recently_finished(is_admin=True)
    assert recent is not None
    assert recent["title"] == "Lanterns S01E07 - Episode 7"
    assert recent["remaining_str"] == "Finished"


@pytest.mark.asyncio
async def test_pause_then_stop_counts_a_playback_once(monkeypatch, runtime):
    import copy

    original_stats = dict(runtime.scrobble_stats)
    original_events = list(runtime.recent_events)
    original_sessions = copy.deepcopy(runtime.playback_mgr.sessions)
    original_finished = copy.deepcopy(runtime.playback_mgr.recently_finished)
    runtime.playback_mgr.clear()
    monkeypatch.setattr(runtime, "save_recent_events", lambda: None)
    monkeypatch.setattr(runtime.activity_delivery_mgr, "save_events", lambda: None)
    monkeypatch.setattr(runtime, "save_scrobble_stats", lambda: None)
    media = ParsedMedia(
        event="media.play",
        username="review-test",
        media_type="movie",
        title="Single Count",
        progress=10,
        duration_ms=7_200_000,
        view_offset_ms=720_000,
        player="Review Player",
    )
    try:
        with (
            patch.object(runtime.trakt, "is_authenticated", return_value=True),
            patch.object(runtime.trakt, "scrobble_start", new_callable=AsyncMock, return_value={"status": "ok"}),
            patch.object(runtime.trakt, "scrobble_stop", new_callable=AsyncMock, return_value={"status": "ok"}) as stop,
            patch.object(runtime, "execute_multi_tracker_dispatch", new_callable=AsyncMock),
        ):
            await runtime.process_media_event(media)
            paused = media.model_copy(update={"event": "media.pause", "progress": 95, "view_offset_ms": 6_840_000})
            await runtime.process_media_event(paused)
            stopped = paused.model_copy(update={"event": "media.stop"})
            result = await runtime.process_media_event(stopped)
            assert result["status"] == "ignored"
            assert stop.await_count == 1
    finally:
        runtime.playback_mgr.sessions.clear()
        runtime.playback_mgr.sessions.update(original_sessions)
        runtime.playback_mgr.recently_finished = original_finished
        runtime.scrobble_stats.clear()
        runtime.scrobble_stats.update(original_stats)
        runtime.recent_events.clear()
        runtime.recent_events.extend(original_events)


@pytest.mark.asyncio
async def test_duplicate_pause_webhook_does_not_duplicate_completed_watch(monkeypatch, runtime):
    """A repeated completion webhook for one active playback session records only one watch."""
    import copy

    original_stats = dict(runtime.scrobble_stats)
    original_events = list(runtime.recent_events)
    original_sessions = copy.deepcopy(runtime.playback_mgr.sessions)
    original_finished = copy.deepcopy(runtime.playback_mgr.recently_finished)
    runtime.playback_mgr.clear()
    monkeypatch.setattr(runtime, "save_recent_events", lambda: None)
    monkeypatch.setattr(runtime.activity_delivery_mgr, "save_events", lambda: None)
    monkeypatch.setattr(runtime, "save_scrobble_stats", lambda: None)
    monkeypatch.setattr(runtime, "execute_multi_tracker_dispatch", AsyncMock())
    client = make_async_test_client(runtime.app)
    play_payload = {
        "event": "media.play",
        "user": True,
        "Account": {"id": 809, "title": "duplicate-test"},
        "Player": {"title": "Duplicate Test Player"},
        "Metadata": {
            "librarySectionType": "movie",
            "type": "movie",
            "title": "One Session Only",
            "year": 2025,
            "duration": 7_200_000,
            "viewOffset": 1_440_000,
        },
    }
    pause_payload = {
        **play_payload,
        "event": "media.pause",
        "Metadata": {**play_payload["Metadata"], "viewOffset": 6_840_000},
    }

    try:
        with (
            patch.object(runtime.trakt, "is_authenticated", return_value=True),
            patch.object(runtime.trakt, "scrobble_start", new_callable=AsyncMock, return_value={"status": "ok"}),
            patch.object(runtime.trakt, "scrobble_stop", new_callable=AsyncMock, return_value={"status": "ok"}) as stop,
        ):
            started = await client.post("/webhook", data={"payload": json.dumps(play_payload)})
            first_pause = await client.post("/webhook", data={"payload": json.dumps(pause_payload)})
            duplicate_pause = await client.post("/webhook", data={"payload": json.dumps(pause_payload)})

        assert started.status_code == 200
        assert first_pause.json()["status"] == "success"
        assert duplicate_pause.json() == {
            "status": "ignored",
            "reason": "Duplicate playback transition for active session",
        }
        assert stop.await_count == 1
        assert sum(event.get("title") == "One Session Only (2025)" for event in runtime.recent_events) == 2
    finally:
        runtime.playback_mgr.sessions.clear()
        runtime.playback_mgr.sessions.update(original_sessions)
        runtime.playback_mgr.recently_finished = original_finished
        runtime.scrobble_stats.clear()
        runtime.scrobble_stats.update(original_stats)
        runtime.recent_events.clear()
        runtime.recent_events.extend(original_events)


def test_playback_manager_zero_offset_progress_estimation():
    """Verify that when playback starts at 0 offset (or view_offset_ms is None/0),
    real-time progress estimation advances as time elapses rather than staying stalled at 0%."""
    import time

    from app.services.playback_manager import PlaybackManager

    pm = PlaybackManager()
    media = ParsedMedia(
        event="media.play",
        username="selits",
        media_type="movie",
        title="The Social Network",
        year=2010,
        duration_ms=7200000,  # 120 minutes (2 hours)
        view_offset_ms=0,
        progress=0.0,
    )
    pm.update_playback(media, state="playing")

    # Simulate 38 minutes (2280 seconds) elapsed since playback began
    key = pm._get_key(media)
    pm.sessions[key]["updated_at"] = time.time() - (38 * 60)

    sessions = pm.get_active_sessions(is_admin=True)
    assert len(sessions) == 1
    s = sessions[0]
    assert s["state"] == "playing"
    # 38 min / 120 min = 31.7%
    assert 31.0 <= s["progress"] <= 33.0
    assert any(f"{m}m left" in s["remaining_str"] for m in (81, 82, 83))

    # Also test when view_offset_ms is None in the stored session dict
    pm.sessions[key]["view_offset_ms"] = None
    sessions_none = pm.get_active_sessions(is_admin=True)
    assert len(sessions_none) == 1
    assert 31.0 <= sessions_none[0]["progress"] <= 33.0
    assert any(f"{m}m left" in sessions_none[0]["remaining_str"] for m in (81, 82, 83))

    # Shared estimator (also used by the Trakt keep-alive heartbeat) handles None offsets
    current_sec, dur_sec = PlaybackManager.estimate_position(pm.sessions[key])
    assert dur_sec == 7200.0
    assert 38 * 60 <= current_sec <= 38 * 60 + 5
    assert PlaybackManager.estimate_position({"duration_ms": None}) is None


def test_playback_manager_stop_preserves_last_known_progress():
    from app.services.playback_manager import PlaybackManager

    manager = PlaybackManager()
    playing = ParsedMedia(
        event="media.play",
        username="review-test",
        media_type="episode",
        title="Episode 2",
        show_title="Carrie",
        progress=42,
        duration_ms=2_400_000,
        view_offset_ms=1_008_000,
        player="Review Player",
    )
    manager.update_playback(playing, state="playing")
    stopped = playing.model_copy(update={"event": "media.stop", "progress": 0, "view_offset_ms": None})

    finished = manager.stop_playback(stopped)

    assert finished["progress"] >= 42

    manager.update_playback(playing, state="playing")
    explicit_zero = stopped.model_copy(update={"view_offset_ms": 0})
    assert manager.stop_playback(explicit_zero)["progress"] == 0


def test_plex_parser_omitted_view_offset_remains_unknown():
    """Verify a missing Plex viewOffset is distinct from an explicit zero offset."""
    payload = {
        "event": "media.play",
        "user": True,
        "Account": {"title": "selits"},
        "Server": {"title": "Home-Server"},
        "Player": {"title": "Plex Web", "uuid": "client-1"},
        "Metadata": {
            "type": "movie",
            "title": "The Social Network",
            "year": 2010,
            "duration": 7200000,
        },
    }
    parsed = parse_plex_webhook(payload, allowed_users=["selits"])
    assert parsed is not None
    assert parsed.view_offset_ms is None
    assert parsed.progress == 0.0


def test_playback_manager_preserves_estimate_when_update_omits_offset():
    import time

    from app.services.playback_manager import PlaybackManager

    manager = PlaybackManager()
    media = ParsedMedia(
        event="media.play",
        username="review-test",
        media_type="movie",
        title="Progress Test",
        duration_ms=3_600_000,
        view_offset_ms=600_000,
        progress=100 / 6,
        player="Review Player",
    )
    manager.update_playback(media, state="playing")
    key = manager._get_key(media)
    manager.sessions[key]["updated_at"] = time.time() - 120

    update = media.model_copy(update={"event": "media.resume", "view_offset_ms": None, "progress": 0})
    session = manager.update_playback(update, state="playing")

    assert session["view_offset_ms"] >= 720_000
    assert session["progress"] >= 20


def test_completed_slot_rejects_replayed_start_until_playback_ends():
    from app.services.playback_manager import PlaybackManager

    now = 1_000.0
    manager = PlaybackManager(clock=lambda: now)
    original = ParsedMedia(
        event="media.play",
        username="fixture",
        media_type="movie",
        title="Fixture film",
        rating_key="1234",
        player="Fixture player",
        duration_ms=100_000,
        view_offset_ms=0,
    )
    session = manager.update_playback(original)
    finished = original.model_copy(update={"event": "media.scrobble", "progress": 95, "view_offset_ms": 95_000})
    manager.mark_scrobbled(finished)
    assert manager.get_active_sessions()[0]["progress"] == 95
    assert manager.set_cowatch_override(session["key"], "exclude") is not None

    now += 10
    unidentified_position = original.model_copy(update={"view_offset_ms": None})
    assert manager.update_playback(unidentified_position)["scrobbled"]
    assert manager.get_cowatch_override(original) == "exclude"

    now += 10
    assert manager.update_playback(original)["scrobbled"]
    manager.stop_playback(finished.model_copy(update={"event": "media.stop"}))
    rewatch = manager.update_playback(original)
    assert not rewatch["scrobbled"]
    assert rewatch["view_offset_ms"] == 0
    assert manager.get_cowatch_override(original) is None
