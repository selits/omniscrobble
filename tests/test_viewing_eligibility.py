"""Gate C contracts for occurrence evidence and saved automatic work."""

import asyncio
import io
import json
import zipfile
from datetime import datetime, timezone
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from app.composition import build_services
from app.operations import (
    ActivityObservation,
    EndpointReference,
    MediaIdentity,
    OperationContext,
    OperationIdentity,
    OperationOrigin,
    OperationProvenance,
    OperationTiming,
    PlaybackSessionReference,
)
from app.plex_parser import ParsedMedia
from app.services.eligibility import EligibilityPolicy
from app.services.incognito_manager import PlaybackSessionIdentity
from app.services.operation_conversion import saved_observation_context, source_facts_from_media
from app.services.queue_manager import process_queue
from tests.helpers import drain_runtime_tasks, make_async_test_client
from tests.test_composition import owned_config


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy", [False, True])
async def test_saved_queue_and_diary_hold_the_private_item_on_a_reused_session_id(runtime, monkeypatch, legacy):
    privacy = runtime.incognito_mgr
    now = 1_800_000_000.0
    monkeypatch.setattr(privacy, "_clock", lambda: now)
    runtime.settings_mgr.update_all_settings({"letterboxd_local_diary": True})
    runtime.settings_mgr.set_tracker_enabled("letterboxd", True)

    def viewing(item_id: int) -> ParsedMedia:
        return ParsedMedia(
            event="media.play",
            username="viewer",
            title=f"Fixture film {item_id}",
            media_type="movie",
            server_type="jellyfin",
            duration_ms=5_400_000,
            rating_key=str(item_id),
            ids={"tmdb": item_id},
            raw_payload={"ServerId": "source-server", "UserId": "viewer-id", "PlaySessionId": "reused-session"},
        )

    first, second = viewing(1), viewing(2)
    saved_second = second.model_copy(update={"rating_key": None}) if legacy else second
    for media, saved in ((first, first), (second, saved_second)):
        assert privacy.allows_operation(saved_observation_context(media, source_facts_from_media(media)))
        await runtime.letterboxd.log_movie_entry(media.title, tmdb_id=media.ids["tmdb"], eligibility_media=saved)
        if media is first:
            now += 1
            assert privacy.close_viewing(
                PlaybackSessionIdentity("jellyfin", "source-server", "viewer-id", "reused-session", native_item_id="1")
            )
    allowed = runtime.queue_mgr.enqueue("sync_history", {"movies": [{"ids": {"tmdb": 1}}]}, eligibility_media=first)
    protected = runtime.queue_mgr.enqueue(
        "sync_history", {"movies": [{"ids": {"tmdb": 2}}]}, eligibility_media=saved_second
    )
    now += 1
    privacy.activate_pause("global")
    now += 1
    assert privacy.resume_pause("global")

    csv = runtime.letterboxd.generate_csv()
    assert first.title in csv
    assert second.title not in csv
    history = AsyncMock(return_value={"added": {"movies": 1}})
    monkeypatch.setattr(runtime.trakt, "sync_history", history)
    result = await process_queue(runtime.trakt, runtime.queue_mgr, eligibility_policy=runtime.multi_tracker.eligibility)
    assert result == {"processed": 1, "succeeded": 1, "failed": 0}
    history.assert_awaited_once_with({"movies": [{"ids": {"tmdb": 1}}]})
    assert runtime.queue_mgr.get_item(allowed)["status"] == "completed"
    assert runtime.queue_mgr.get_item(protected)["status"] == "pending"


@pytest.mark.asyncio
async def test_saved_watch_times_hold_expired_pause_rows_and_preserve_earlier_diary_entries(runtime, monkeypatch):
    privacy = runtime.incognito_mgr
    now = datetime(2026, 1, 2, 12, tzinfo=timezone.utc).timestamp()
    monkeypatch.setattr(privacy, "_clock", lambda: now)
    runtime.settings_mgr.set_server_enabled("plex", True)
    runtime.settings_mgr.update_all_settings({"letterboxd_local_diary": True})
    runtime.settings_mgr.set_tracker_enabled("letterboxd", True)
    runtime.settings_mgr.update_rules_settings({"min_duration_seconds": 0})
    privacy.activate_pause("global", duration_seconds=60)
    watched_during_pause = now + 20
    now += 60
    for day in ("2026-01-01", "2026-01-02", "2026-01-03"):
        await runtime.letterboxd.log_movie_entry(f"Diary {day}", watched_date=day)

    csv = runtime.letterboxd.generate_csv()
    assert "Diary 2026-01-01" in csv
    assert "Diary 2026-01-02" not in csv
    assert "Diary 2026-01-03" in csv
    assert privacy.store.rows("session_decisions") == []

    cross = runtime.cross_tracker_sync
    item = {
        "id": "catalog-test",
        "title": "Fixture film",
        "media_type": "movie",
        "ids": {"tmdb": 23},
        "direction": "trakt_to_simkl",
        "sync_type": "watched",
        "watched_at": watched_during_pause,
    }
    server_item = {**item, "server": "plex", "action_recommended": "mark_plex_watched"}
    send = AsyncMock(return_value={"status": "success"})
    monkeypatch.setattr(cross.simkl, "bulk_sync_history", send)
    monkeypatch.setattr(cross, "is_configured", lambda: True)
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    assert not runtime.reverse_sync_mgr.reconciliation_eligibility(server_item).eligible
    assert runtime.reverse_sync_mgr.reconciliation_eligibility({**server_item, "watched_at": now}).eligible
    cross._last_diff = [item, {**item, "id": "after-pause", "watched_at": now}]
    result = await cross.execute_sync(direction="both", wait_for_completion=True)
    assert result["skipped"] == result["success"] == 1
    send.assert_awaited_once_with({"movies": [{"title": "Fixture film", "ids": {"tmdb": 23}, "watched_at": now}]})


@pytest.mark.asyncio
@pytest.mark.parametrize("refresh_fails", [False, True])
async def test_global_pause_invalidates_existing_letterboxd_snapshot(runtime, monkeypatch, refresh_fails):
    privacy = runtime.incognito_mgr
    now = 1_800_000_000.0
    monkeypatch.setattr(privacy, "_clock", lambda: now)
    runtime.settings_mgr.update_all_settings({"letterboxd_local_diary": True})
    runtime.settings_mgr.set_tracker_enabled("letterboxd", True)
    media = ParsedMedia(
        event="media.play",
        username="viewer",
        title="Fixture film",
        media_type="movie",
        server_type="jellyfin",
        duration_ms=5_400_000,
        rating_key="fixture-item",
        ids={"tmdb": 23},
        raw_payload={"ServerId": "source-server", "UserId": "viewer-id", "PlaySessionId": "fixture-session"},
    )
    assert privacy.allows_operation(saved_observation_context(media, source_facts_from_media(media)))
    await runtime.letterboxd.log_movie_entry(media.title, tmdb_id=23, eligibility_media=media)
    runtime.cloud_sync_mgr.write_diary_snapshot(runtime.letterboxd)
    snapshot = runtime.cloud_sync_mgr.exports_dir / "letterboxd_diary.csv"
    assert media.title in snapshot.read_text()

    now += 1
    async with make_async_test_client(runtime.app) as client:
        if refresh_fails:

            def unavailable():
                raise OSError("Fixture export failure")

            monkeypatch.setattr(runtime.letterboxd, "generate_csv", unavailable)
        response = await client.post("/api/incognito/enable", json={"duration_minutes": None})
        assert (await client.get("/api/incognito/status")).json()["active"] is True
        if refresh_fails:
            assert response.status_code == 503
            assert not snapshot.exists()
            return
        assert response.status_code == 200
        fresh = await client.get("/api/letterboxd/export")
        assert snapshot.read_text() == fresh.text
        assert media.title not in fresh.text
        now += 1
        assert (await client.post("/api/incognito/disable")).status_code == 200
        assert media.title not in snapshot.read_text()


@pytest.mark.asyncio
async def test_held_aggregate_rows_are_hidden_and_cannot_be_applied(runtime, monkeypatch):
    runtime.settings_mgr.set_server_enabled("plex", True)
    runtime.settings_mgr.update_rules_settings({"ignore_path_patterns": ["/restricted/"]})
    unknown = {
        "id": "plex:movie:42",
        "server": "plex",
        "type": "movie",
        "title": "Unverified catalog entry",
        "ids": {"tmdb": 42},
        "action_recommended": "mark_plex_watched",
        "rating_key": "42",
        "duration_ms": 5_400_000,
        "file_path": "/destination/title.mkv",
    }
    allowed = {
        **unknown,
        "id": "plex:movie:43",
        "title": "Eligible source entry",
        "action_recommended": "sync_to_trakt",
        "file_path": "/source/title.mkv",
    }
    manager = runtime.reverse_sync_mgr
    monkeypatch.setattr(manager, "scan_discrepancies", AsyncMock(return_value=[unknown, allowed]))
    mark = AsyncMock(return_value=True)
    monkeypatch.setattr(manager.plex, "mark_as_watched", mark)
    history = AsyncMock(return_value={"status": 201})
    monkeypatch.setattr(runtime.trakt, "sync_history", history)
    async with make_async_test_client(runtime.app) as client:
        preview = (await client.post("/api/sync/reconcile/preview", json={})).json()
        assert [row["id"] for row in preview["items"]] == [allowed["id"]]
        assert len(preview["unresolved"]) == 1
        assert unknown["title"] not in str(preview)
        runtime.settings_mgr.update_rules_settings({"ignore_path_patterns": ["/source/"]})
        applied = await client.post("/api/sync/reconcile", json={"preview_id": preview["preview_id"]})
        assert applied.json()["skipped"] == 1
    mark.assert_not_awaited()
    history.assert_not_awaited()


@pytest.mark.asyncio
async def test_server_rechecks_after_async_account_lookup(runtime, monkeypatch):
    runtime.settings_mgr.set_server_enabled("jellyfin", True)
    server = runtime.reverse_sync_mgr.jellyfin
    server.base_url = "https://server.example.test"
    server.token = "synthetic-token"
    sent = Mock(return_value=httpx.Response(204))

    async def resolve_account():
        runtime.settings_mgr.update_rules_settings({"ignore_path_patterns": ["/restricted/"]})
        return "synthetic-account"

    monkeypatch.setattr(server, "get_default_user_id", resolve_account)
    row = {
        "id": "jellyfin:movie:42",
        "server": "jellyfin",
        "type": "movie",
        "title": "Catalog entry",
        "action_recommended": "mark_jellyfin_watched",
        "rating_key": "42",
        "duration_ms": 5_400_000,
    }
    async with httpx.AsyncClient(transport=httpx.MockTransport(sent)) as http:
        monkeypatch.setattr(server, "get_client", lambda: http)
        result = await runtime.reverse_sync_mgr.execute_reconciliation(preview_items=[row])
    assert result["skipped"] == 1
    assert result["failed"] == 0
    sent.assert_not_called()


@pytest.mark.asyncio
async def test_scoped_viewing_guard_holds_replay_and_diary_without_conflating_rewatches(tmp_path, monkeypatch):
    guard = Mock(side_effect=lambda context: context.playback.session_id != "private")
    config = owned_config(tmp_path / "viewing")
    original = build_services(config, viewing_guard=guard)
    payload = {"movies": [{"ids": {"tmdb": 42}}]}

    def film(session):
        facts = {"ServerId": "source-instance", "UserId": "source-account"}
        if session:
            facts["PlaySessionId"] = session
        return ParsedMedia(
            event="media.scrobble",
            username="display-name",
            title="Same Film",
            media_type="movie",
            server_type="jellyfin",
            ids={"tmdb": 42},
            duration_ms=5_400_000,
            raw_payload=facts,
        )

    sessions = ("earlier", "private", None, "rewatch")
    queue_items = [
        original.queue.enqueue("sync_history", payload, eligibility_media=film(session)) for session in sessions
    ]
    for day, session in enumerate(sessions, 1):
        original.settings.update_all_settings({"letterboxd_local_diary": True})
        await original.trackers.letterboxd.log_movie_entry(
            "Same Film", watched_date=f"2026-12-0{day}", tmdb_id=42, eligibility_media=film(session)
        )
    await original.aclose()

    reopened = build_services(config, viewing_guard=guard)
    try:
        reopened.settings.set_tracker_enabled("letterboxd", True)
        tracker = AsyncMock()
        tracker.sync_history.return_value = {"status": 201}
        policy = reopened.multi_tracker.eligibility
        assert not policy.admits_observation(film("private"), "webhook_jellyfin")
        assert policy.admits_observation(film("rewatch"), "webhook_jellyfin")
        assert (await process_queue(tracker, reopened.queue, eligibility_policy=policy))["succeeded"] == 2
        assert tracker.sync_history.await_count == 2
        assert [reopened.queue.get_item(item)["status"] for item in queue_items] == [
            "completed",
            "pending",
            "pending",
            "completed",
        ]
        csv = reopened.trackers.letterboxd.generate_csv()
        assert "2026-12-01" in csv and "2026-12-04" in csv
        assert "2026-12-02" not in csv and "2026-12-03" not in csv
        assert "source-account" not in csv

        aggregate = {
            "id": "aggregate",
            "direction": "trakt_to_simkl",
            "sync_type": "watched",
            "media_type": "movie",
            "duration_ms": 5_400_000,
            "watched_at": "2026-12-04T10:00:00Z",
            "ids": {"tmdb": 42},
        }
        assert reopened.cross_sync.reconciliation_eligibility(aggregate).code == "viewing_unverified"
        reopened.cross_sync._last_diff = [aggregate]
        monkeypatch.setattr(reopened.trackers.trakt, "is_authenticated", lambda: True)
        monkeypatch.setattr(reopened.cross_sync, "is_configured", lambda: True)
        send = AsyncMock()
        monkeypatch.setattr(reopened.trackers.simkl, "bulk_sync_history", send)
        applied = await reopened.cross_sync.execute_sync(wait_for_completion=True)
        assert applied["skipped"] == 1
        assert applied["failed"] == 0
        send.assert_not_awaited()
    finally:
        await reopened.aclose()


def test_incognito_policy_holds_live_viewing_before_capture_and_keeps_rating_independent(runtime):
    media = ParsedMedia(
        event="media.play",
        username="display-name",
        title="Private title",
        media_type="movie",
        server_type="jellyfin",
        rating_key="native-item-42",
        ids={"tmdb": 42},
        raw_payload={
            "ServerId": "source-instance",
            "UserId": "upstream-account",
            "PlaySessionId": "playback-session",
            "DeviceId": "device-uuid",
        },
    )
    policy = runtime.multi_tracker.eligibility
    runtime.incognito_mgr.activate_pause("global")

    assert not policy.admits_observation(media, "webhook_jellyfin")
    decision = runtime.incognito_mgr.get_decision(
        PlaybackSessionIdentity("jellyfin", "source-instance", "upstream-account", "playback-session")
    )
    assert decision is not None and decision.decision == "ambiguous"
    assert "Private title" not in runtime.incognito_mgr.store.db_path.read_bytes().decode("latin-1")

    rating = media.model_copy(update={"event": "media.rate", "rating": 8})
    assert policy.admits_observation(rating, "webhook_jellyfin")


@pytest.mark.asyncio
async def test_reconciliation_holds_saved_private_history_after_pause_resumes(runtime, monkeypatch):
    manager = runtime.incognito_mgr
    now = manager._clock()
    manager.activate_pause("global")
    manager.decide_viewing(
        PlaybackSessionIdentity("jellyfin", "source-instance", "upstream-account", "private-session"),
        owner_id=None,
        started_at=now + 5,
        ended_at=now + 10,
        media_type="movie",
        canonical_ids={"tmdb": 42},
    )
    manager.resume_pause("global")

    server_item = {
        "id": "plex:movie:42",
        "server": "plex",
        "type": "movie",
        "title": "Catalog film",
        "ids": {"tmdb": 42},
        "action_recommended": "mark_plex_watched",
        "rating_key": "42",
    }
    cross_tracker_item = {
        "media_type": "movie",
        "title": "Catalog film",
        "ids": {"tmdb": 42},
        "sync_type": "watched",
        "duration_ms": 5_400_000,
    }

    assert not runtime.reverse_sync_mgr.reconciliation_eligibility(server_item).eligible
    assert not manager.allows_saved_media(
        ParsedMedia(
            event="letterboxd.export",
            username="",
            media_type="movie",
            title="Catalog film",
            ids={"tmdb": 42},
        ),
        now + 7,
    )

    runtime.settings_mgr.set_server_enabled("plex", True)
    mark_watched = AsyncMock(return_value=True)
    monkeypatch.setattr(runtime.reverse_sync_mgr.plex, "mark_as_watched", mark_watched)
    server_result = await runtime.reverse_sync_mgr.execute_reconciliation(preview_items=[server_item])
    assert server_result["skipped"] == 1
    mark_watched.assert_not_awaited()

    cross_sync = runtime.cross_tracker_sync
    later_watch_time = datetime.fromtimestamp(now + 30, timezone.utc).isoformat()
    held = []
    eligible = []
    for direction in ("trakt_to_simkl", "simkl_to_trakt"):
        item = {**cross_tracker_item, "direction": direction}
        held.extend(
            [
                {**item, "id": f"{direction}-private", "watched_at": now + 7},
                {**item, "id": f"{direction}-ambiguous"},
            ]
        )
        eligible.append({**item, "id": f"{direction}-rewatch", "watched_at": later_watch_time})
    cross_sync._last_diff = held + eligible
    assert all(not cross_sync.reconciliation_eligibility(item).eligible for item in held)
    assert all(cross_sync.reconciliation_eligibility(item).eligible for item in eligible)
    monkeypatch.setattr(cross_sync, "is_configured", lambda: True)
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    send_to_simkl = AsyncMock(return_value={"status": "success"})
    send_to_trakt = AsyncMock(return_value={"added": {"movies": 1}})
    monkeypatch.setattr(runtime.simkl, "bulk_sync_history", send_to_simkl)
    monkeypatch.setattr(runtime.trakt, "sync_history", send_to_trakt)
    cross_result = await cross_sync.execute_sync(direction="both", wait_for_completion=True)
    assert cross_result["skipped"] == 4
    assert cross_result["success"] == 2
    assert cross_result["failed"] == 0
    expected = {"movies": [{"title": "Catalog film", "ids": {"tmdb": 42}, "watched_at": later_watch_time}]}
    send_to_simkl.assert_awaited_once_with(expected)
    send_to_trakt.assert_awaited_once_with(expected)
    assert cross_sync._last_diff == held


def test_incognito_policy_uses_plex_player_uuid_and_native_item_fallback(runtime):
    media = ParsedMedia(
        event="media.play",
        username="display-name",
        title="Private title",
        media_type="episode",
        server_type="plex",
        rating_key="item-42",
        ids={"tvdb": 42},
        season=1,
        episode=2,
        raw_payload={
            "Account": {"id": 7, "title": "display-name"},
            "Server": {"uuid": "plex-instance"},
            "Player": {"uuid": "plex-player-uuid", "title": "Living room"},
        },
    )
    runtime.incognito_mgr.activate_pause("global")

    assert not runtime.multi_tracker.eligibility.admits_observation(media, "webhook_plex")
    decision = runtime.incognito_mgr.get_decision(
        PlaybackSessionIdentity(
            "plex",
            "plex-instance",
            "7",
            player_id="plex-player-uuid",
            native_item_id="item-42",
        )
    )
    assert decision is not None
    assert decision.identity_confidence == "possible"
    assert decision.decision == "ambiguous"


@pytest.mark.asyncio
async def test_private_webhook_is_not_captured_or_dispatched(runtime, monkeypatch):
    runtime.settings_mgr.set_server_enabled("jellyfin", True)
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "incognito-listen-fixture")
    runtime.incognito_mgr.activate_pause("global")
    send_history = AsyncMock()
    monkeypatch.setattr(runtime.trakt, "sync_history", send_history)
    payload = {
        "NotificationType": "PlaybackStart",
        "ServerId": "source-instance",
        "UserId": "upstream-account",
        "PlaySessionId": "private-session",
        "DeviceId": "device-uuid",
        "Item": {
            "Id": "native-item-99",
            "Type": "Movie",
            "Name": "Uncaptured private title",
            "ProviderIds": {"Tmdb": "99"},
        },
    }

    async with make_async_test_client(runtime.app) as client:
        headers = {"x-webhook-secret": "incognito-listen-fixture"}
        opened = await client.get("/api/debug/listen-status", headers=headers)
        response = await client.post("/webhook/jellyfin", json=payload, headers=headers)
        listened = await client.get(
            "/api/debug/listen-status", params={"after": opened.json()["cursor"]}, headers=headers
        )

    assert response.status_code == 200
    assert response.json()["status"] == "ignored"
    assert listened.json() == opened.json()
    assert runtime.webhook_debugger.get_history() == []
    send_history.assert_not_awaited()
    assert b"Uncaptured private title" not in runtime.incognito_mgr.store.db_path.read_bytes()


@pytest.mark.asyncio
async def test_listener_rechecks_captured_playback_after_incognito_skip(runtime, monkeypatch):
    runtime.settings_mgr.set_server_enabled("jellyfin", True)
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "incognito-listen-fixture")
    headers = {"x-webhook-secret": "incognito-listen-fixture"}
    payload = {
        "NotificationType": "PlaybackStart",
        "ServerId": "fixture-server",
        "UserId": "fixture-account",
        "PlaySessionId": "fixture-session",
        "Item": {"Id": "fixture-item", "Type": "Movie", "Name": "Fixture"},
    }
    async with make_async_test_client(runtime.app) as client:
        endpoint = "/api/debug/listen-status"
        start = (await client.get(endpoint, headers=headers)).json()
        params = {"after": start["cursor"]}
        assert (await client.post("/webhook/jellyfin", headers=headers, json=payload)).status_code == 200
        visible = (await client.get(endpoint, headers=headers, params=params)).json()
        assert visible["attempt"]["outcome"] == "received"

        identity = PlaybackSessionIdentity(
            "jellyfin", "fixture-server", "fixture-account", "fixture-session", native_item_id="fixture-item"
        )
        decision = runtime.incognito_mgr.get_decision(identity)
        assert decision is not None and runtime.incognito_mgr.skip_session(decision.decision_id)
        assert runtime.webhook_debugger.get_history() == []
        assert (await client.get(endpoint, headers=headers, params=params)).json() == start


@pytest.mark.asyncio
async def test_private_standalone_scrobble_is_not_captured_or_dispatched(runtime, monkeypatch):
    secret = "standalone-incognito-secret"
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", secret)
    runtime.incognito_mgr.activate_pause("global")
    send_history = AsyncMock()
    monkeypatch.setattr(runtime.trakt, "sync_history", send_history)

    payload = {
        "action": "scrobble",
        "title": "Uncaptured standalone title",
        "media_type": "movie",
        "progress": 100,
        "ids": {"tmdb": 991},
        "player": "Standalone test player",
    }
    async with make_async_test_client(runtime.app, headers={"x-webhook-secret": secret}) as client:
        response = await client.post("/api/scrobble", json=payload)
        assert response.status_code == 200
        assert response.json()["status"] == "ignored"
        assert runtime.incognito_mgr.resume_pause("global")
        delayed = await client.post("/api/scrobble", json=payload)
        assert delayed.status_code == 200
        assert delayed.json()["status"] == "ignored"
    assert runtime.webhook_debugger.get_history() == []
    send_history.assert_not_awaited()
    assert b"Uncaptured standalone title" not in runtime.incognito_mgr.store.db_path.read_bytes()


@pytest.mark.asyncio
async def test_pause_during_tracker_write_holds_automatic_viewing_notifications(runtime, monkeypatch):
    runtime.settings_mgr.update_rules_settings({"movie_scrobble_threshold": 90})
    runtime.settings_mgr.set_server_enabled("jellyfin", True)
    runtime.incognito_mgr.decide_viewing(
        PlaybackSessionIdentity(
            "jellyfin", "fixture-server", "fixture-account", "fixture-session", native_item_id="fixture-item"
        ),
        owner_id=None,
        started_at=runtime.incognito_mgr._clock() - 60,
        media_type="movie",
        canonical_ids={},
        explicit_start=True,
    )
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    monkeypatch.setattr(
        runtime.settings_mgr,
        "get_custom_notifications",
        lambda: {
            "notification_routes": {
                "scrobble": {"destinations": ["discord"]},
                "rate": {"destinations": ["discord"]},
                "failure": {"destinations": ["discord"]},
            }
        },
    )
    monkeypatch.setattr(runtime.notifier, "_get_discord_url", lambda: "https://discord.example.invalid/hooks/sample")
    requests = []

    def notify(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(204)

    async def complete_first_tracker_write(_payload):
        runtime.incognito_mgr.activate_pause("global")
        return {"action": "scrobble"}

    monkeypatch.setattr(runtime.trakt, "scrobble_stop", complete_first_tracker_write)
    history = AsyncMock(return_value={"added": {"movies": 1}})
    monkeypatch.setattr(runtime.trakt, "sync_history", history)
    payload = {
        "NotificationType": "UserDataSaved",
        "PlayedToCompletion": True,
        "ServerId": "fixture-server",
        "UserId": "fixture-account",
        "PlaySessionId": "fixture-session",
        "RunTimeTicks": 61800000000,
        "PlaybackPositionTicks": 55620000000,
        "Item": {"Id": "fixture-item", "Type": "Movie", "Name": "Fixture film", "RunTimeTicks": 61800000000},
    }
    async with httpx.AsyncClient(transport=httpx.MockTransport(notify)) as notifications:
        monkeypatch.setattr(runtime.notifier, "get_client", lambda: notifications)
        async with make_async_test_client(runtime.app) as client:
            completion = await client.post("/webhook/jellyfin", json=payload)
        assert completion.status_code == 200
        assert completion.json().get("action") == "mark_watched", completion.json()
        await drain_runtime_tasks(runtime)
        assert not requests
        history.assert_not_awaited()

        protected = ParsedMedia(
            event="media.scrobble",
            media_type="movie",
            title="Fixture film",
            username="viewer",
            server_type="jellyfin",
            rating_key="fixture-item",
            raw_payload=payload,
        )
        assert not await runtime.notifier.send_failure_alert(protected, "Trakt", "Fixture failure", "viewer")
        assert not requests

        rating = ParsedMedia(
            event="media.rate", media_type="movie", title="Fixture rating", username="viewer", rating=8
        )
        await runtime.notifier.dispatch(rating, "rate")
        assert len(requests) == 1


@pytest.mark.asyncio
async def test_pause_committed_during_authentication_blocks_tracker_send(runtime, monkeypatch):
    media = ParsedMedia(
        event="media.play",
        username="display-name",
        title="In-flight session",
        media_type="movie",
        server_type="jellyfin",
        rating_key="native-item-42",
        raw_payload={
            "ServerId": "source-instance",
            "UserId": "upstream-account",
            "PlaySessionId": "playback-session",
        },
    )
    policy = runtime.multi_tracker.eligibility
    assert policy.live_viewing(media).eligible
    requests = []

    def transport(request):
        requests.append(request)
        return httpx.Response(200, json={"added": {"movies": 1}})

    async def authenticate_headers(*, authenticated=True):
        runtime.incognito_mgr.activate_pause("global")
        return {"Authorization": "Bearer synthetic", "Content-Type": "application/json"}

    monkeypatch.setattr(runtime.trakt, "_get_headers", authenticate_headers)
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        monkeypatch.setattr(runtime.trakt, "get_client", lambda: client)
        result = await policy.send(media, "trakt", "history", runtime.trakt.sync_history({"movies": []}))

    assert result["send_blocked"] is True
    assert requests == []


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["complete", "failed_page", "truncated_page"])
async def test_trakt_watch_scan_uses_all_pages_or_rejects_partial_history(runtime, monkeypatch, outcome):
    pages = []

    def response(request):
        assert request.url.params["extended"] == "full"
        page = int(request.url.params["page"])
        pages.append(page)
        if page == 2 and outcome == "failed_page":
            return httpx.Response(503)
        return httpx.Response(
            200,
            headers={
                "X-Pagination-Page": str(page),
                "X-Pagination-Page-Count": "2",
                "X-Pagination-Item-Count": "3" if outcome == "truncated_page" else "2",
            },
            json=[{"movie": {"runtime": 90, "ids": {"tmdb": page}}}],
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as http:
        monkeypatch.setattr(runtime.trakt, "get_client", lambda: http)
        monkeypatch.setattr(runtime.trakt, "get_valid_token", AsyncMock(return_value="synthetic-token"))
        if outcome == "complete":
            rows = await runtime.trakt.get_watched_movies()
            assert [row["movie"]["ids"]["tmdb"] for row in rows] == [1, 2]
        else:
            with pytest.raises(RuntimeError, match="complete watched history|all advertised items"):
                await runtime.trakt.get_watched_movies()
    assert pages == [1, 2]


@pytest.mark.asyncio
async def test_trakt_watch_scan_rejects_missing_pagination_metadata(runtime, monkeypatch):
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, json=[]))) as http:
        monkeypatch.setattr(runtime.trakt, "get_client", lambda: http)
        monkeypatch.setattr(runtime.trakt, "get_valid_token", AsyncMock(return_value="synthetic-token"))
        with pytest.raises(RuntimeError, match="incomplete pagination"):
            await runtime.trakt.get_watched_movies()


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [{"error": "unauthorized", "status": 401}, [{"rating": 8}]])
async def test_trakt_rating_scan_rejects_provider_errors_or_malformed_rows(runtime, monkeypatch, body):
    monkeypatch.setattr(runtime.trakt, "_get_authenticated", AsyncMock(return_value=body))
    with pytest.raises(RuntimeError, match="ratings snapshot"):
        await runtime.trakt.get_ratings("movies")


@pytest.mark.asyncio
async def test_ratings_do_not_write_letterboxd_watch_diary_during_pause(runtime, monkeypatch, offline_anime_resolution):
    now = 1_800_000_000.0
    monkeypatch.setattr(runtime.incognito_mgr, "_clock", lambda: now)
    monkeypatch.setattr(runtime.letterboxd, "_clock", lambda: now)
    runtime.settings_mgr.update_all_settings({"letterboxd_local_diary": True})
    runtime.settings_mgr.set_tracker_enabled("letterboxd", True)

    movie_rating = ParsedMedia(
        event="media.rate",
        username="viewer",
        title="Paused Film",
        year=2025,
        media_type="movie",
        server_type="plex",
        rating=9.0,
        duration_ms=5_400_000,
        ids={"tmdb": 501, "imdb": "tt0000501"},
        raw_payload={"event": "media.rate", "Account": {"id": "7", "title": "viewer"}, "Server": {"uuid": "srv"}},
    )

    runtime.incognito_mgr.activate_pause("global")
    movie_res = await runtime.multi_tracker.dispatch_rating(
        movie_rating, runtime.trakt, 9, selected_trackers=["letterboxd"]
    )

    assert "letterboxd" not in movie_res["trackers"]
    assert "letterboxd" in movie_res["skipped"]
    assert runtime.letterboxd.get_entries() == []
    assert "Paused Film" not in runtime.letterboxd.generate_csv()
    # Rating rejection must not pollute session_decisions with a null-start exclusion.
    assert runtime.incognito_mgr.list_exclusions() == ()

    # Pre-existing Letterboxd diary rows whose source was media.rate during a paused day stay withheld.
    paused_date = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")
    await runtime.letterboxd.log_movie_entry(
        "Leaked Rated Film",
        year=2025,
        rating=9.0,
        watched_date=paused_date,
        tmdb_id=502,
        eligibility_media=movie_rating,
    )
    now += 60
    runtime.incognito_mgr.resume_pause("global")
    assert "Leaked Rated Film" not in runtime.letterboxd.generate_csv()

    # After resume, rating an unrelated movie succeeds on Letterboxd.
    now += 90_000
    after_movie = movie_rating.model_copy(update={"title": "Allowed Film", "ids": {"tmdb": 777}})
    res_movie_after = await runtime.multi_tracker.dispatch_rating(
        after_movie, runtime.trakt, 9, selected_trackers=["letterboxd"]
    )
    assert "letterboxd" in res_movie_after["trackers"]
    assert "Allowed Film" in runtime.letterboxd.generate_csv()


@pytest.mark.asyncio
async def test_timed_pause_automatic_expiry_refreshes_on_disk_letterboxd_snapshot(runtime, monkeypatch):
    now = datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc).timestamp()
    monkeypatch.setattr(runtime.incognito_mgr, "_clock", lambda: now)
    monkeypatch.setattr(runtime.letterboxd, "_clock", lambda: now)
    runtime.settings_mgr.update_all_settings({"letterboxd_local_diary": True})
    runtime.settings_mgr.set_tracker_enabled("letterboxd", True)

    older = ParsedMedia(
        event="media.scrobble",
        username="viewer",
        title="Earlier Classic",
        year=2020,
        media_type="movie",
        server_type="plex",
        duration_ms=5_400_000,
        ids={"tmdb": 901},
        raw_payload={"Account": {"id": "7", "title": "viewer"}, "Server": {"uuid": "srv"}},
    )
    await runtime.letterboxd.log_movie_entry(
        older.title, year=2020, watched_date="2026-01-01", tmdb_id=901, eligibility_media=older
    )
    runtime.cloud_sync_mgr.write_diary_snapshot(runtime.letterboxd)
    snapshot = runtime.cloud_sync_mgr.exports_dir / "letterboxd_diary.csv"
    assert "Earlier Classic" in snapshot.read_text(encoding="utf-8")

    # 1. Without lifespan: automatic expiry refreshes the on-disk CSV on read/export/status checks.
    async with make_async_test_client(runtime.app) as client:
        res = await client.post("/api/incognito/enable", json={"duration_minutes": 30})
        assert res.status_code == 200
        assert "Earlier Classic" not in snapshot.read_text(encoding="utf-8")

        now += 30 * 60 + 5
        live_export = await client.get("/api/letterboxd/export")
        assert live_export.status_code == 200
        assert "Earlier Classic" in live_export.text
        assert snapshot.read_text(encoding="utf-8") == live_export.text

    # 2. With lifespan running: the expiry timer refreshes the on-disk CSV with zero subsequent requests.
    sleep_called = asyncio.Event()

    async def advancing_sleep(delay: float) -> None:
        nonlocal now
        if delay == pytest.approx(1800.0, abs=2.0):
            now += delay + 1.0
            sleep_called.set()
            return
        await asyncio.Future()

    monkeypatch.setattr(runtime, "sleep", advancing_sleep)
    async with runtime.lifespan(runtime.app):
        async with make_async_test_client(runtime.app) as client:
            res = await client.post("/api/incognito/enable", json={"duration_minutes": 30})
            assert res.status_code == 200
        await asyncio.wait_for(sleep_called.wait(), timeout=2.0)
        await asyncio.sleep(0)
        assert "Earlier Classic" in snapshot.read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_restore_backup_invalidates_stale_letterboxd_snapshot_on_refresh_failure(runtime, monkeypatch):
    runtime.settings_mgr.update_all_settings({"letterboxd_local_diary": True})
    runtime.settings_mgr.set_tracker_enabled("letterboxd", True)
    snapshot = runtime.cloud_sync_mgr.exports_dir / "letterboxd_diary.csv"
    snapshot.write_text("Title\nPre-Restore Stale Film\n", encoding="utf-8")
    archive = io.BytesIO()
    incognito_snapshot = runtime.incognito_mgr.store.backup_snapshot()
    assert incognito_snapshot is not None
    with zipfile.ZipFile(archive, "w") as backup:
        backup.writestr("data/letterboxd_diary.json", json.dumps([]))
        backup.writestr("data/incognito.db", incognito_snapshot)

    def fail_csv() -> str:
        raise OSError("Simulated export disk failure")

    monkeypatch.setattr(runtime.letterboxd, "generate_csv", fail_csv)
    files = {"backup_file": ("backup.zip", archive.getvalue(), "application/zip")}
    async with make_async_test_client(runtime.app) as client:
        response = await client.post("/api/restore", files=files)
    assert response.status_code == 503
    assert not snapshot.exists()


@pytest.mark.asyncio
async def test_restore_backup_invalidates_snapshot_even_when_queue_restore_is_busy(runtime, monkeypatch):
    runtime.settings_mgr.update_all_settings({"letterboxd_local_diary": True})
    runtime.settings_mgr.set_tracker_enabled("letterboxd", True)
    snapshot = runtime.cloud_sync_mgr.exports_dir / "letterboxd_diary.csv"
    snapshot.write_text("Title\nPrevious export\n", encoding="utf-8")
    queue_snapshot = runtime.queue_mgr.backup_snapshot()
    incognito_snapshot = runtime.incognito_mgr.store.backup_snapshot()
    assert queue_snapshot is not None and incognito_snapshot is not None
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as backup:
        backup.writestr("data/queue.db", queue_snapshot)

    monkeypatch.setattr(runtime.queue_mgr, "_active_deliveries", 1)
    files = {"backup_file": ("backup.zip", archive.getvalue(), "application/zip")}
    async with make_async_test_client(runtime.app) as client:
        response = await client.post("/api/restore", files=files)

    assert response.status_code == 409
    assert runtime.incognito_mgr.global_status().coverage == "incomplete"
    assert not snapshot.exists()
    pending_marker = runtime.cloud_sync_mgr.exports_dir / ".letterboxd_diary.csv.pending"
    assert pending_marker.exists()

    # Retrying with a valid backup after the queue becomes idle must regenerate the CSV snapshot.
    monkeypatch.setattr(runtime.queue_mgr, "_active_deliveries", 0)
    with runtime.incognito_mgr.store.transaction() as connection:
        connection.execute("UPDATE store_meta SET value='complete' WHERE key='protection_coverage'")
    retry_archive = io.BytesIO()
    restored_records = [
        {"Title": "Restored After Retry", "Year": 2024, "_source_context": {"duration_ms": 5_400_000}},
    ]
    with zipfile.ZipFile(retry_archive, "w") as backup:
        backup.writestr("data/queue.db", queue_snapshot)
        backup.writestr("data/incognito.db", incognito_snapshot)
        backup.writestr("data/letterboxd_diary.json", json.dumps(restored_records))
    retry_files = {"backup_file": ("retry.zip", retry_archive.getvalue(), "application/zip")}
    async with make_async_test_client(runtime.app) as client:
        retry_response = await client.post("/api/restore", files=retry_files)

    assert retry_response.status_code == 200
    assert snapshot.exists()
    assert not pending_marker.exists()
    assert "Restored After Retry" in snapshot.read_text(encoding="utf-8")


def test_eligibility_occurrence_accepts_playback_native_item_id():
    seen = []

    def guard(ctx: OperationContext) -> bool:
        seen.append(ctx)
        return True

    policy = EligibilityPolicy(
        media_filter=lambda _media: (True, "Allowed"),
        tracker_enabled=lambda _tracker: True,
        viewing_guard=guard,
    )
    source = EndpointReference(service="plex", account="7", instance="plex-server")
    context = OperationContext(
        identity=OperationIdentity(),
        action="scrobble",
        payload=ActivityObservation(media=MediaIdentity(media_type="movie")),
        source=source,
        playback=PlaybackSessionReference(source=source, player_id="tv-1", native_item_id="rk-99"),
        timing=OperationTiming(),
        provenance=OperationProvenance(origin=OperationOrigin.ACTIVITY, original_event="media.scrobble"),
    )
    media = ParsedMedia(
        event="media.scrobble",
        username="viewer",
        title="Queued Plex Film",
        media_type="movie",
        server_type="plex",
        duration_ms=5_400_000,
    )
    decision = policy.saved_viewing(media, context=context)
    assert decision.eligible
    assert seen == [context]


@pytest.mark.asyncio
async def test_viewing_completion_blocks_tmdb_anime_lookup_and_mirror_lookup_during_pause(runtime, monkeypatch):
    now = 1_800_000_000.0
    monkeypatch.setattr(runtime.incognito_mgr, "_clock", lambda: now)
    runtime.settings_mgr.set_tracker_enabled("tmdb", True)
    runtime.settings_mgr.set_tracker_enabled("anilist", True)
    monkeypatch.setattr(runtime.anilist, "is_authenticated", lambda: True)
    runtime.tmdb.api_key = "synthetic-tmdb-key"
    runtime.tmdb.session_id = "synthetic-tmdb-session"
    runtime.tmdb.account_id = "12345"

    outbound_requests = []

    def mock_transport(request: httpx.Request) -> httpx.Response:
        outbound_requests.append((request.method, str(request.url)))
        return httpx.Response(200, json={"status_code": 1})

    anime_resolve = AsyncMock(return_value={"is_anime": True, "anilist_id": 99, "episode_number": 1, "episodes": 12})
    monkeypatch.setattr(runtime.multi_tracker.anime_resolver, "resolve", anime_resolve)

    media = ParsedMedia(
        event="media.scrobble",
        username="viewer",
        title="Private Watch",
        year=2025,
        media_type="movie",
        server_type="jellyfin",
        duration_ms=5_400_000,
        rating_key="priv-item",
        ids={"tmdb": 4242, "imdb": "tt0004242"},
        raw_payload={"ServerId": "srv", "UserId": "acct", "PlaySessionId": "priv-session"},
    )

    runtime.incognito_mgr.activate_pause("global")
    async with httpx.AsyncClient(transport=httpx.MockTransport(mock_transport)) as http_client:
        monkeypatch.setattr(runtime.tmdb, "get_client", lambda: http_client)

        scrobble_res = await runtime.multi_tracker.dispatch_scrobble(
            "scrobble", media, runtime.trakt, 100.0, selected_trackers=["tmdb", "anilist"]
        )
        assert scrobble_res["trackers"] == []
        assert {"tmdb", "anilist"}.issubset(scrobble_res["skipped"])
        assert outbound_requests == []
        assert anime_resolve.await_count == 0

        manual_media = media.model_copy(update={"event": "manual.scrobble"})
        manual_media._explicit_viewing = True
        manual_res = await runtime.multi_tracker.dispatch_manual_scrobble(
            manual_media, runtime.trakt, selected_trackers=["tmdb", "anilist"]
        )
        assert manual_res["synced_trackers"] == []
        assert {"tmdb", "anilist"}.issubset(manual_res.get("skipped", {}))
        assert outbound_requests == []
        assert anime_resolve.await_count == 0

    # Mirroring must not even call find_item() on the destination server while Incognito holds the viewing.
    monkeypatch.setattr(runtime.settings_mgr, "is_multi_server_mirroring_enabled", lambda: True)
    runtime.settings_mgr.set_server_enabled("plex", True)
    monkeypatch.setattr(runtime.reverse_sync_mgr.plex, "is_configured", lambda: True)
    find_item = AsyncMock(return_value={"rating_key": "plex-1"})
    monkeypatch.setattr(runtime.reverse_sync_mgr.plex, "find_item", find_item)
    mirror_res = await runtime.reverse_sync_mgr.mirror_watched_status(media, source_server="jellyfin")
    assert mirror_res["results"]["mirrored"] == []
    assert len(mirror_res["results"]["skipped"]) == 1
    assert find_item.await_count == 0


@pytest.mark.asyncio
async def test_background_anime_dispatch_and_midflight_stats_respect_incognito(runtime, monkeypatch):
    now = 1_800_000_000.0
    monkeypatch.setattr(runtime.incognito_mgr, "_clock", lambda: now)
    runtime.settings_mgr.set_tracker_enabled("anilist", True)
    monkeypatch.setattr(runtime.anilist, "is_enabled", lambda: True)
    monkeypatch.setattr(runtime.anilist, "is_authenticated", lambda: True)

    anime_resolve = AsyncMock(return_value={"is_anime": True, "anilist_id": 77, "episode_number": 1, "episodes": 12})
    monkeypatch.setattr(runtime.anime_resolver, "resolve", anime_resolve)

    partner_anilist = Mock()
    partner_anilist.is_authenticated.return_value = True
    partner_anilist.update_progress = AsyncMock(return_value={"status": "success"})
    monkeypatch.setattr(
        runtime.user_mgr,
        "get_tracker_client",
        lambda _user, tracker: partner_anilist if tracker == "anilist" else None,
    )

    media = ParsedMedia(
        event="media.scrobble",
        username="viewer",
        title="Private Anime Ep 1",
        show_title="Private Anime",
        media_type="episode",
        season=1,
        episode=1,
        server_type="jellyfin",
        duration_ms=1_440_000,
        rating_key="anime-item",
        ids={"tmdb": 7777},
        raw_payload={"ServerId": "srv", "UserId": "acct", "PlaySessionId": "anime-priv-session"},
    )

    runtime.incognito_mgr.activate_pause("global")
    await runtime.execute_multi_tracker_dispatch(media, "mark_watched", "media.scrobble", 100.0)
    assert anime_resolve.await_count == 0

    cowatch_status = await runtime.execute_cowatch_sync(
        media, "mark_watched", targets=["partner"], selected_trackers=["anilist"]
    )
    assert cowatch_status == "skipped"
    assert anime_resolve.await_count == 0
    assert partner_anilist.update_progress.await_count == 0

    # Mid-flight pause during Trakt scrobble_stop must not increment lifetime watch stats.
    runtime.incognito_mgr.resume_pause("global")
    now += 60
    live_media = media.model_copy(
        update={
            "event": "media.stop",
            "progress": 95.0,
            "raw_payload": {
                "NotificationType": "PlaybackStart",
                "ServerId": "srv",
                "UserId": "acct",
                "PlaySessionId": "midflight-stat-session",
            },
        }
    )
    runtime.scrobble_stats["total"] = 0
    runtime.scrobble_stats["episodes"] = 0
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)

    async def pause_during_scrobble(_payload):
        runtime.incognito_mgr.activate_pause("global")
        return {"status": "skipped", "send_blocked": True}

    monkeypatch.setattr(runtime.trakt, "scrobble_stop", AsyncMock(side_effect=pause_during_scrobble))
    await runtime.process_media_event(live_media, endpoint_name="webhook_jellyfin")
    assert runtime.scrobble_stats["total"] == 0
    assert runtime.scrobble_stats["episodes"] == 0
