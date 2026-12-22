"""Unit and integration tests for Plan 05: Trakt-independent Simkl reconciliation & anime cross-sync."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.services.cross_tracker_sync import CrossTrackerSyncManager
from app.services.eligibility import EligibilityPolicy
from app.services.reverse_sync_manager import reconciliation_direction_matches
from app.services.server_reconciliation import (
    SimklLibrary,
    simkl_history_payload,
    simkl_rating_payload,
)
from tests.helpers import make_async_test_client


def test_simkl_library_diff_and_payload_scoping() -> None:
    lib = SimklLibrary()
    lib.add_history(
        movies=[
            {
                "status": "completed",
                "last_watched_at": "2026-10-01T12:00:00Z",
                "user_rating": 9,
                "movie": {"title": "Spirited Away", "year": 2001, "ids": {"imdb": "tt0245429", "tmdb": 129}},
            }
        ],
        shows=[],
    )

    movie_diffs = lib.compare(
        "plex",
        "movie",
        [
            {
                "rating_key": "m1",
                "title": "Spirited Away",
                "year": 2001,
                "ids": {"imdb": "tt0245429"},
                "is_watched": False,
                "user_rating": None,
            },
            {
                "rating_key": "m2",
                "title": "Arrival",
                "year": 2016,
                "ids": {"imdb": "tt2543164"},
                "is_watched": True,
                "user_rating": 8,
            },
        ],
        ratings=True,
    )
    by_id = {d["id"]: d for d in movie_diffs}
    assert by_id["simkl:plex:movie:m1"]["status"] == "simkl_only"
    assert by_id["simkl:plex:movie:m1"]["action_recommended"] == "mark_plex_watched"
    assert by_id["simkl:plex:movie:m1"]["mode"] == "server_to_simkl"
    assert by_id["simkl:plex:movie:m2"]["status"] == "plex_only"
    assert by_id["simkl:plex:movie:m2"]["action_recommended"] == "sync_to_simkl"
    assert reconciliation_direction_matches("sync_to_simkl", "server_to_simkl") is True
    assert reconciliation_direction_matches("mark_plex_watched", "simkl_to_server") is True

    ep_item = {
        "type": "episode",
        "title": "Nevermind",
        "series_title": "Friday Night Lights",
        "series_year": 2006,
        "year": 2007,
        "season": 1,
        "episode": 11,
        "ids": {"imdb": "tt0912345"},
        "series_ids": {"tvdb": 79480},
    }
    hist_payload = simkl_history_payload(ep_item)
    assert hist_payload["shows"][0]["year"] == 2006
    assert hist_payload["shows"][0]["ids"] == {"tvdb": 79480}
    assert hist_payload["shows"][0]["seasons"][0]["episodes"][0] == {"number": 11}

    rating_payload = simkl_rating_payload(ep_item, 8.7)
    assert rating_payload["shows"][0]["ids"] == {"tvdb": 79480}
    assert rating_payload["shows"][0]["seasons"][0]["episodes"][0] == {"number": 11, "rating": 9}


@pytest.mark.asyncio
async def test_server_to_simkl_works_without_trakt(runtime, monkeypatch) -> None:
    monkeypatch.setattr(runtime.Config, "ALLOW_OPEN_ADMIN", True)
    runtime.settings_mgr.set_server_enabled("plex", True)
    runtime.settings_mgr.set_tracker_enabled("simkl", True)
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: False)
    monkeypatch.setattr(runtime.simkl, "is_authenticated", lambda: True)

    async def fake_simkl_all_items(media_type: str = "movies", date_from=None):
        if media_type == "movies":
            return {
                "movies": [
                    {
                        "status": "completed",
                        "last_watched_at": "2026-10-01T10:00:00Z",
                        "movie": {"title": "Spirited Away", "year": 2001, "ids": {"imdb": "tt0245429"}},
                    }
                ]
            }
        return {"shows": [], "anime": []}

    monkeypatch.setattr(runtime.simkl, "get_all_items", fake_simkl_all_items)
    bulk_history = AsyncMock(return_value={"status": "success", "added": {"movies": 1}})
    monkeypatch.setattr(runtime.simkl, "bulk_sync_history", bulk_history)

    plex = runtime.reverse_sync_mgr.plex
    monkeypatch.setattr(plex, "is_configured", lambda: True)
    monkeypatch.setattr(
        plex, "get_library_sections", AsyncMock(return_value=[{"key": "1", "type": "movie", "title": "Movies"}])
    )
    monkeypatch.setattr(
        plex,
        "get_movies",
        AsyncMock(
            return_value=[
                {
                    "rating_key": "101",
                    "title": "Spirited Away",
                    "year": 2001,
                    "ids": {"imdb": "tt0245429"},
                    "duration_ms": 5_400_000,
                    "is_watched": False,
                    "user_rating": None,
                },
                {
                    "rating_key": "102",
                    "title": "Arrival",
                    "year": 2016,
                    "ids": {"imdb": "tt2543164"},
                    "duration_ms": 5_400_000,
                    "is_watched": True,
                    "last_viewed_at": "2026-10-02T10:00:00Z",
                    "user_rating": None,
                },
            ]
        ),
    )
    mark_watched = AsyncMock(return_value=True)
    monkeypatch.setattr(plex, "mark_as_watched", mark_watched)

    async with make_async_test_client(runtime.app) as client:
        preview_resp = await client.post(
            "/api/sync/reconcile/preview",
            json={"mode": "server_to_simkl", "server": "plex"},
        )
        assert preview_resp.status_code == 200
        preview = preview_resp.json()
        assert preview["mode"] == "server_to_simkl"
        assert preview["total"] == 2, f"unresolved={preview['unresolved']}"

        exec_resp = await client.post(
            "/api/sync/reconcile",
            json={"mode": "server_to_simkl", "server": "plex", "preview_id": preview["preview_id"]},
        )
        assert exec_resp.status_code == 200
        result = exec_resp.json()
        assert result["status"] == "success"
        assert result["reconciled"] == 2
        assert mark_watched.await_count == 1
        assert bulk_history.await_count == 1

        # Episode preview with series_ids (and empty episode ids) should be high confidence.
        demo_preview = (
            await client.post(
                "/api/sync/reconcile/preview?demo=true",
                json={"mode": "server_to_simkl", "server": "plex"},
            )
        ).json()
        ep_row = next(item for item in demo_preview["items"] if item["type"] == "episode")
        assert ep_row["match_confidence"] == "high"
        assert demo_preview["warnings"] == []


@pytest.mark.asyncio
async def test_anime_cross_sync_simkl_only_pacing_and_provenance(tmp_path: Path) -> None:
    provenance = tmp_path / "cross_sync_provenance.json"
    trakt = MagicMock()
    trakt.is_authenticated.return_value = False
    simkl = MagicMock()
    simkl.is_authenticated.return_value = True
    simkl.get_all_items = AsyncMock(
        return_value={
            "anime": [
                {
                    "show": {"title": "Frieren", "year": 2023, "ids": {"anilist": 154587, "mal": 52991}},
                    "user_rating": 9,
                    "seasons": [
                        {"number": 1, "episodes": [{"number": 1, "watched": True}, {"number": 5, "watched": True}]}
                    ],
                }
            ]
        }
    )
    anilist = MagicMock()
    anilist.is_authenticated.return_value = True
    anilist.update_progress = AsyncMock(return_value={"status": "success"})
    anilist.update_rating = AsyncMock(return_value={"status": "success"})
    mal = MagicMock()
    mal.is_authenticated.return_value = True
    mal.update_progress = AsyncMock(return_value={"status": "success"})
    mal.update_rating = AsyncMock(return_value={"status": "success"})

    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    mgr = CrossTrackerSyncManager(
        trakt_client=trakt,
        simkl_client=simkl,
        anilist_client=anilist,
        mal_client=mal,
        provenance_file=provenance,
        sleep=fake_sleep,
    )
    diff = await mgr.scan_discrepancies(force=True)
    directions = {item["direction"] for item in diff}
    assert directions == {"simkl_to_anilist", "simkl_to_mal"}

    result = await mgr.execute_sync(wait_for_completion=True, scan_id=mgr.scan_id)
    assert result["status"] == "completed"
    assert result["success"] == 2
    assert result["failed"] == 0
    assert anilist.update_progress.await_args.args == (154587, 5)
    assert mal.update_progress.await_args.args == (52991, 5)
    assert anilist.update_rating.await_count == 1
    assert mal.update_rating.await_count == 1
    assert sleeps == [0.75, 0.75, 0.75]
    assert provenance.exists()
    records = mgr.get_provenance(10)
    assert {r["direction"] for r in records} == {"simkl_to_anilist", "simkl_to_mal"}


@pytest.mark.asyncio
async def test_anime_cross_sync_respects_incognito_guard() -> None:
    policy = EligibilityPolicy(
        media_filter=lambda _media: (True, ""),
        tracker_enabled=lambda _tracker: True,
        anime_progress_guard=lambda _media, _resolved: False,
    )
    simkl = MagicMock()
    simkl.is_authenticated.return_value = True
    simkl.get_all_items = AsyncMock(
        return_value={
            "anime": [
                {
                    "show": {"title": "Frieren", "year": 2023, "ids": {"anilist": 154587}},
                    "seasons": [{"number": 1, "episodes": [{"number": 2, "watched": True}]}],
                }
            ]
        }
    )
    anilist = MagicMock()
    anilist.is_authenticated.return_value = True
    anilist.update_progress = AsyncMock(return_value={"status": "success"})

    mgr = CrossTrackerSyncManager(
        simkl_client=simkl,
        anilist_client=anilist,
        eligibility_policy=policy,
    )
    diff = await mgr.scan_discrepancies(force=True)
    assert len(diff) == 1
    assert mgr.reconciliation_eligibility(diff[0]).eligible is False
