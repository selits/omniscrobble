from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from app.plex_parser import ParsedMedia
from app.services.queue_manager import QueueManager, process_queue


@pytest.mark.asyncio
async def test_process_queue_dispatches_anilist_mal_and_tmdb(tmp_path):
    qm = QueueManager(db_path=tmp_path / "queue.db")
    media = ParsedMedia(
        event="media.scrobble",
        username="alice",
        server_type="plex",
        media_type="episode",
        title="Ep 1",
        show_title="Test Anime",
        season=1,
        episode=1,
    )
    qm.enqueue(
        "anilist_update_progress",
        {"media_id": 101, "episode": 1, "total_episodes": 12},
        eligibility_media=media,
    )
    qm.enqueue(
        "anilist_update_rating",
        {"media_id": 101, "rating": 9.0},
        eligibility_media=media,
    )
    qm.enqueue(
        "mal_update_progress",
        {"anime_id": 202, "episode": 1, "total_episodes": 12},
        eligibility_media=media,
    )
    qm.enqueue(
        "mal_update_rating",
        {"anime_id": 202, "rating": 9},
        eligibility_media=media,
    )
    qm.enqueue(
        "tmdb_sync_rating",
        {"media_type": "movie", "tmdb_id": "303", "rating": 8},
        eligibility_media=media,
    )
    qm.enqueue(
        "tmdb_sync_watchlist",
        {"media_type": "movie", "tmdb_id": "303", "watchlist": True},
        eligibility_media=media,
    )

    trakt = MagicMock()
    anilist = MagicMock()
    anilist.is_enabled.return_value = True
    anilist.is_authenticated.return_value = True
    anilist.update_progress = AsyncMock(return_value={"status": "ok"})
    anilist.update_rating = AsyncMock(return_value={"status": "ok"})

    mal = MagicMock()
    mal.is_enabled.return_value = True
    mal.is_authenticated.return_value = True
    mal.update_progress = AsyncMock(return_value={"status": "ok"})
    mal.update_rating = AsyncMock(return_value={"status": "ok"})

    tmdb = MagicMock()
    tmdb.is_enabled.return_value = True
    tmdb.is_authenticated.return_value = True
    tmdb.sync_rating = AsyncMock(return_value={"status": "ok"})
    tmdb.sync_watchlist = AsyncMock(return_value={"status": "ok"})

    res = await process_queue(
        trakt,
        qm,
        anilist_client=anilist,
        mal_client=mal,
        tmdb_client=tmdb,
    )
    assert res["succeeded"] == 6
    assert res["failed"] == 0
    assert qm.get_pending_count() == 0
    anilist.update_progress.assert_awaited_once()
    anilist.update_rating.assert_awaited_once()
    mal.update_progress.assert_awaited_once()
    mal.update_rating.assert_awaited_once()
    tmdb.sync_rating.assert_awaited_once()
    tmdb.sync_watchlist.assert_awaited_once()


@pytest.mark.asyncio
async def test_process_queue_holds_secondary_when_unauthenticated(tmp_path):
    qm = QueueManager(db_path=tmp_path / "queue.db")
    qm.enqueue("tmdb_sync_rating", {"media_type": "movie", "tmdb_id": "303", "rating": 8})

    tmdb = MagicMock()
    tmdb.is_enabled.return_value = True
    tmdb.is_authenticated.return_value = False
    res = await process_queue(MagicMock(), qm, tmdb_client=tmdb)
    assert res["processed"] == 0
    assert qm.get_pending_count() == 1


@pytest.mark.asyncio
async def test_process_queue_uses_saved_viewing_for_secondary_progress(tmp_path):
    qm = QueueManager(db_path=tmp_path / "queue.db")
    media = ParsedMedia(
        event="media.scrobble",
        username="alice",
        server_type="plex",
        media_type="episode",
        title="Ep 1",
        show_title="Private Anime",
        season=1,
        episode=1,
    )
    qm.enqueue(
        "anilist_update_progress",
        {"media_id": 101, "episode": 1, "total_episodes": 12},
        eligibility_media=media,
    )

    eligibility = MagicMock()
    eligibility.destination.return_value = MagicMock(eligible=True, code="eligible", reason="ok")
    eligibility.saved_viewing.return_value = MagicMock(eligible=False, code="incognito", reason="Held")

    anilist = MagicMock()
    anilist.is_enabled.return_value = True
    anilist.is_authenticated.return_value = True
    anilist.update_progress = AsyncMock(return_value={"status": "ok"})

    res = await process_queue(MagicMock(), qm, anilist_client=anilist, eligibility_policy=eligibility)
    assert res["processed"] == 0
    eligibility.saved_viewing.assert_called_once()
    anilist.update_progress.assert_not_awaited()


@pytest.mark.asyncio
async def test_process_queue_fails_malformed_secondary_payload_immediately(tmp_path):
    qm = QueueManager(db_path=tmp_path / "queue.db")
    item_id = qm.enqueue("anilist_update_progress", {"episode": 1})  # missing media_id

    anilist = MagicMock()
    anilist.is_enabled.return_value = True
    anilist.is_authenticated.return_value = True
    anilist.update_progress = AsyncMock(return_value={"status": "ok"})

    res = await process_queue(MagicMock(), qm, anilist_client=anilist)
    assert res["failed"] == 1
    item = qm.get_item(item_id)
    assert item is not None
    assert item["status"] == "failed"
    assert item["retry_count"] == 1
    anilist.update_progress.assert_not_awaited()
