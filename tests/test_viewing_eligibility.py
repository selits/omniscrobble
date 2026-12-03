"""Gate C contracts for occurrence evidence and saved automatic work."""

from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from app.composition import build_services
from app.plex_parser import ParsedMedia
from app.services.queue_manager import process_queue
from tests.helpers import make_async_test_client
from tests.test_composition import owned_config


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


@pytest.mark.asyncio
@pytest.mark.parametrize("complete", [True, False])
async def test_trakt_watch_scan_uses_all_pages_or_rejects_partial_history(runtime, monkeypatch, complete):
    pages = []

    def response(request):
        assert request.url.params["extended"] == "full"
        page = int(request.url.params["page"])
        pages.append(page)
        if page == 2 and not complete:
            return httpx.Response(503)
        return httpx.Response(
            200,
            headers={"X-Pagination-Page": str(page), "X-Pagination-Page-Count": "2"},
            json=[{"movie": {"runtime": 90, "ids": {"tmdb": page}}}],
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as http:
        monkeypatch.setattr(runtime.trakt, "get_client", lambda: http)
        monkeypatch.setattr(runtime.trakt, "get_valid_token", AsyncMock(return_value="synthetic-token"))
        if complete:
            rows = await runtime.trakt.get_watched_movies()
            assert [row["movie"]["ids"]["tmdb"] for row in rows] == [1, 2]
        else:
            with pytest.raises(RuntimeError, match="complete watched history"):
                await runtime.trakt.get_watched_movies()
    assert pages == [1, 2]
