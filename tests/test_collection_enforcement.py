"""Collection enforcement and boundary-recheck tests (Scenarios N05, N21-N26)."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from app.services.eligibility import EligibilityPolicy, send_with_eligibility
from app.services.queue_manager import QueueManager, process_queue
from tests.helpers import make_async_test_client


@pytest.mark.asyncio
async def test_n21_n26_disabled_collection_blocks_all_automatic_paths_and_notifications(runtime):
    """N21 & N26: Disabled env+dashboard blocks Plex/routed/Sonarr/Radarr even with NOTIFY_ON_COLLECTION=true."""
    client = make_async_test_client(runtime.app)
    http_calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        http_calls.append(str(request.url))
        return httpx.Response(200, json={"added": {"movies": 1, "episodes": 1}})

    plex_payload = {
        "event": "library.new",
        "Account": {"title": "viewer"},
        "Server": {"title": "Plex", "uuid": "srv-1"},
        "Metadata": {
            "type": "movie",
            "title": "Bad Monkey",
            "year": 2024,
            "duration": 3600000,
            "Guid": [{"id": "imdb://tt15203646"}],
            "librarySectionTitle": "Movies",
        },
    }
    sonarr_payload = {
        "eventType": "Download",
        "series": {"title": "Stick", "year": 2025, "tvdbId": 456789},
        "episodes": [{"episodeNumber": 1, "seasonNumber": 1, "title": "Pilot"}],
        "episodeFile": {"quality": "WEBDL-1080p"},
    }
    radarr_payload = {
        "eventType": "Download",
        "movie": {"title": "Bad Monkey", "year": 2024, "tmdbId": 12345, "imdbId": "tt15203646"},
        "movieFile": {"quality": "WEBDL-1080p"},
    }

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as mock_http:
        with (
            patch.object(runtime.Config, "WEBHOOK_SECRET", "col-secret"),
            patch.object(runtime.Config, "ALLOW_OPEN_ADMIN", False),
            patch.object(runtime.Config, "SYNC_COLLECTION", False),
            patch.object(runtime.Config, "NOTIFY_ON_COLLECTION", True),
            patch.object(runtime.Config, "PLEX_ALLOWED_USERS", []),
            patch.object(runtime.trakt, "is_authenticated", return_value=True),
            patch.object(runtime.trakt, "get_client", return_value=mock_http),
            patch.object(runtime.notifier, "send_failure_alert", new_callable=AsyncMock) as failure_alert,
            patch.object(runtime.notifier, "dispatch", new_callable=AsyncMock) as media_dispatch,
        ):
            headers = {"x-webhook-secret": "col-secret"}
            runtime.settings_mgr.set_server_enabled("plex", True)
            await client.post(
                "/api/settings",
                json={"sync_collection": False, "notifications": {"notify_on_collection": True}},
                headers=headers,
            )

            res_plex = await client.post("/webhook", headers=headers, data={"payload": json.dumps(plex_payload)})
            assert res_plex.status_code == 200
            assert res_plex.json()["status"] == "ignored"

            await client.put(
                "/api/automation/rules",
                headers=headers,
                json=[
                    {
                        "name": "Route movies",
                        "enabled": True,
                        "conditions": {"media_types": ["movie"]},
                        "action": "route",
                        "trackers": ["trakt"],
                    }
                ],
            )
            res_routed = await client.post("/webhook", headers=headers, data={"payload": json.dumps(plex_payload)})
            assert res_routed.status_code == 200
            assert res_routed.json()["status"] == "skipped"
            await client.put("/api/automation/rules", headers=headers, json=[])

            res_sonarr = await client.post("/sonarr", headers=headers, json=sonarr_payload)
            assert res_sonarr.status_code == 200
            assert res_sonarr.json()["status"] == "ignored"

            res_radarr = await client.post("/radarr", headers=headers, json=radarr_payload)
            assert res_radarr.status_code == 200
            assert res_radarr.json()["status"] == "ignored"

    assert http_calls == []
    failure_alert.assert_not_awaited()
    media_dispatch.assert_not_awaited()


@pytest.mark.asyncio
async def test_n05_n22_n25_disabled_collection_holds_queue_without_starving_history_then_resumes(tmp_path, runtime):
    """N05, N22, N25: Queued sync_collection stays pending with unchanged attempts; sync_history drains normally."""
    queue = QueueManager(tmp_path / "col_hold.db")
    col_id = queue.enqueue("sync_collection", {"movies": [{"title": "Stick", "year": 2025}]}, username="default")
    hist_id = queue.enqueue(
        "sync_history",
        {"movies": [{"title": "Normal Watch", "year": 2024, "watched_at": "2026-12-16T01:00:00Z"}]},
        username="default",
    )

    with (
        patch.object(runtime.Config, "SYNC_COLLECTION", False),
        patch.object(runtime.trakt, "is_authenticated", return_value=True),
        patch.object(runtime.trakt, "sync_collection", new_callable=AsyncMock) as mock_col,
        patch.object(runtime.trakt, "sync_history", new_callable=AsyncMock) as mock_hist,
    ):
        mock_col.return_value = {"added": {"movies": 1}}
        mock_hist.return_value = {"added": {"movies": 1}}

        runtime.settings_mgr.set_sync_collection(False)
        res_disabled = await process_queue(
            runtime.trakt,
            queue,
            settings_manager=runtime.settings_mgr,
            collection_enabled=runtime.settings_mgr.is_sync_collection_enabled,
        )
        assert res_disabled == {"processed": 1, "succeeded": 1, "failed": 0}
        mock_col.assert_not_awaited()
        mock_hist.assert_awaited_once()
        held_row = queue.get_item(col_id)
        assert held_row is not None and held_row["status"] == "pending" and held_row["retry_count"] == 0
        assert queue.get_item(hist_id)["status"] == "completed"

        # Fail closed when policy/settings are missing
        no_policy = await process_queue(runtime.trakt, queue)
        assert no_policy == {"processed": 0, "succeeded": 0, "failed": 0}
        mock_col.assert_not_awaited()

        # Re-enable collection and drain resumes
        runtime.settings_mgr.set_sync_collection(True)
        res_enabled = await process_queue(
            runtime.trakt,
            queue,
            settings_manager=runtime.settings_mgr,
            collection_enabled=runtime.settings_mgr.is_sync_collection_enabled,
        )
        assert res_enabled == {"processed": 1, "succeeded": 1, "failed": 0}
        mock_col.assert_awaited_once()
        assert queue.get_item(col_id)["status"] == "completed"


@pytest.mark.asyncio
async def test_n23_n24_disable_mid_flight_blocks_before_retry_and_preserves_dispatched_result(runtime):
    """N23 & N24: Disabling after claim/429 blocks subsequent HTTP retries while preserving dispatched outcome."""
    calls: list[str] = []
    enabled = [True]

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        # Simulate disabling collection right after the first 429 HTTP dispatch
        enabled[0] = False
        return httpx.Response(429, headers={"Retry-After": "0"})

    policy = EligibilityPolicy(
        media_filter=lambda _m: (True, "Allowed"),
        tracker_enabled=lambda _t: True,
        collection_enabled=lambda: enabled[0],
        collection_disabled_reason=lambda: ("Collection sync disabled", "Collection sync disabled"),
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as mock_http:
        with (
            patch.object(runtime.trakt, "is_authenticated", return_value=True),
            patch.object(runtime.trakt, "get_client", return_value=mock_http),
            patch.object(
                runtime.trakt, "_get_headers", new_callable=AsyncMock, return_value={"Authorization": "Bearer x"}
            ),
            patch.object(runtime.trakt, "_sleep", new_callable=AsyncMock),
        ):
            # Case A: disabled before first POST (blocked immediately, zero HTTP calls)
            enabled[0] = False
            runtime.trakt._collection_limit_until = runtime.clock() + 1000.0
            blocked_res = await send_with_eligibility(
                lambda: policy.destination("trakt", "collection", "movie"),
                runtime.trakt.sync_collection({"movies": [{"title": "Blocked"}]}),
            )
            assert blocked_res["send_blocked"] is True
            assert blocked_res["code"] == "collection_disabled"
            assert calls == []

            # Case B: enabled for dispatch #1 (429), then disabled before retry #2
            runtime.trakt._collection_limit_until = None
            enabled[0] = True
            dispatched_res = await send_with_eligibility(
                lambda: policy.destination("trakt", "collection", "movie"),
                runtime.trakt.sync_collection({"movies": [{"title": "Dispatched"}]}),
            )
            assert len(calls) == 1
            assert dispatched_res["status"] == 429
            assert "retry_blocked" in dispatched_res


@pytest.mark.asyncio
async def test_sonarr_radarr_mid_flight_disable_does_not_mark_queued_or_increment_stats(runtime, monkeypatch):
    """Temporary error whose retry is blocked after mid-flight disable must stay failed, not queued."""
    runtime.settings_mgr.set_sync_collection(True)
    client = make_async_test_client(runtime.app)

    async def fake_sync_collection(_payload):
        runtime.settings_mgr.set_sync_collection(False)
        return {"status": 503, "error": "Service unavailable", "retry_blocked": "Collection disabled during retry"}

    dispatched_notifs: list[tuple] = []
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.trakt, "sync_collection", fake_sync_collection)
    monkeypatch.setattr(
        runtime.notifier, "dispatch", AsyncMock(side_effect=lambda *a, **kw: dispatched_notifs.append(a))
    )

    before_stats = runtime.scrobble_stats.get("collections", 0)
    with (
        patch.object(runtime.Config, "WEBHOOK_SECRET", "adm-secret"),
        patch.object(runtime.Config, "ALLOW_OPEN_ADMIN", False),
    ):
        res_sonarr = await client.post(
            "/sonarr?token=adm-secret",
            json={
                "eventType": "Download",
                "series": {"title": "Stick", "year": 2025, "tvdbId": 456789},
                "episodes": [{"seasonNumber": 1, "episodeNumber": 4, "title": "Ep 4"}],
                "episodeFile": {"quality": "WEBDL-1080p"},
            },
        )
        runtime.settings_mgr.set_sync_collection(True)
        res_radarr = await client.post(
            "/radarr?token=adm-secret",
            json={
                "eventType": "Download",
                "movie": {"title": "Example Movie", "year": 2025, "tmdbId": 12345, "imdbId": "tt15203646"},
                "movieFile": {"quality": "WEBDL-1080p"},
            },
        )

    assert res_sonarr.status_code == 200
    assert res_sonarr.json()["status"] == "failed"
    assert res_radarr.status_code == 200
    assert res_radarr.json()["status"] == "failed"
    assert runtime.scrobble_stats.get("collections", 0) == before_stats
    assert runtime.queue_mgr.get_pending_count() == 0
    assert dispatched_notifs == []
