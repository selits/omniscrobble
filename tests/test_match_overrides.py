"""Unit and integration tests for persistent catalog match overrides (Plan 01)."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from app.plex_parser import ParsedMedia
from app.services.anime_resolver import AnimeResolver
from app.services.backup_manifest import BACKUP_FILES
from app.services.match_override_manager import MatchOverrideError, MatchOverrideManager
from tests.helpers import _ensure_servers_enabled_for_tests, make_async_test_client  # noqa: F401

pytestmark = pytest.mark.usefixtures("_ensure_servers_enabled_for_tests")


def test_crud_deduplication_and_persistence(tmp_path: Path) -> None:
    store = tmp_path / "match_overrides.json"
    mgr = MatchOverrideManager(store)

    created = mgr.upsert_override(
        media_type="episode",
        match_title="Friday Night Lights",
        server_type="plex",
        match_year=2006,
        ids={"imdb": "TT0758745", "tmdb": "2178", "tvdb": "79480"},
        override_title="Friday Night Lights",
        override_show_year=2006,
    )
    assert created["ids"] == {"imdb": "tt0758745", "tmdb": 2178, "tvdb": 79480}
    assert created["ids_scope"] == "show"

    # Upserting same key updates in place instead of duplicating.
    updated = mgr.upsert_override(
        media_type="episode",
        match_title="  friday night lights  ",
        server_type="plex",
        match_year=2006,
        ids={"imdb": "tt0758745", "tvdb": 79480, "anilist": "99"},
        override_show_year=2006,
    )
    assert updated["id"] == created["id"]
    assert len(mgr.list_overrides()) == 1
    assert updated["ids"]["anilist"] == 99

    # Reload from disk preserves entry.
    reloaded = MatchOverrideManager(store)
    assert reloaded.get_override(created["id"]) is not None
    assert reloaded.delete_override(created["id"]) is True
    assert reloaded.delete_override(created["id"]) is False
    assert reloaded.list_overrides() == []


def test_corrupt_file_and_future_schema_guards(tmp_path: Path) -> None:
    store = tmp_path / "match_overrides.json"
    store.write_text("{not valid json", encoding="utf-8")
    mgr = MatchOverrideManager(store)
    assert mgr.list_overrides() == []
    assert list(tmp_path.glob("match_overrides.json.invalid-*"))

    future_store = tmp_path / "future_overrides.json"
    future_store.write_text(json.dumps({"version": 99, "overrides": []}), encoding="utf-8")
    future_mgr = MatchOverrideManager(future_store)
    with pytest.raises(MatchOverrideError, match="newer schema"):
        future_mgr.upsert_override(
            media_type="movie",
            match_title="Dune",
            ids={"tmdb": 438631},
        )


def test_lookup_precedence_and_remake_year_safety(tmp_path: Path) -> None:
    mgr = MatchOverrideManager(tmp_path / "match_overrides.json")
    mgr.upsert_override(
        media_type="episode",
        match_title="The Office",
        server_type="any",
        match_year=2001,
        ids={"tvdb": 78107},
    )
    mgr.upsert_override(
        media_type="episode",
        match_title="The Office",
        server_type="plex",
        match_year=2005,
        ids={"tvdb": 73244},
    )
    mgr.upsert_override(
        media_type="episode",
        match_title="The Office",
        server_type="plex",
        match_year=2005,
        show_rating_key="12345",
        ids={"tvdb": 99999},
    )

    # show_rating_key wins over title/year.
    hit_rk = mgr.find_match(
        media_type="episode",
        title="The Office",
        year=2005,
        server_type="plex",
        show_rating_key="12345",
    )
    assert hit_rk is not None and hit_rk["ids"]["tvdb"] == 99999

    # Exact year differentiates remakes.
    hit_2001 = mgr.find_match(media_type="episode", title="The Office", year=2001, server_type="plex")
    hit_2005 = mgr.find_match(media_type="episode", title="The Office", year=2005, server_type="plex")
    assert hit_2001 is not None and hit_2001["ids"]["tvdb"] == 78107
    assert hit_2005 is not None and hit_2005["ids"]["tvdb"] == 73244

    # Conflicting year with no wildcard returns None.
    assert mgr.find_match(media_type="episode", title="The Office", year=2024, server_type="plex") is None


def test_episode_metadata_scoping_never_falls_back_to_episode_year_or_leaks_ids(tmp_path: Path) -> None:
    mgr = MatchOverrideManager(tmp_path / "match_overrides.json")
    mgr.upsert_override(
        media_type="episode",
        match_title="Friday Night Lights",
        server_type="plex",
        match_year=2006,
        ids={"imdb": "tt0758745", "tvdb": 79480},
        override_show_year=2006,
    )
    # Episode has air year=2007 and episode-scoped IDs only, show_year=None.
    media = ParsedMedia(
        event="media.scrobble",
        username="viewer",
        media_type="episode",
        title="Nevermind",
        show_title="Friday Night Lights",
        year=2007,
        show_year=None,
        season=1,
        episode=11,
        ids={"imdb": "tt0912345"},
        ids_scope="episode",
        server_type="plex",
    )
    enriched, applied = mgr.apply_to_media(media, record_hit=True)
    assert applied is not None
    # Show-level override enriched show_ids without overwriting or leaking episode ids.
    assert enriched.show_ids == {"imdb": "tt0758745", "tvdb": 79480}
    assert enriched.ids == {"imdb": "tt0912345"}
    assert enriched.show_year == 2006
    assert enriched.ids_scope == "episode"

    # Conflicting year (episode air year 2007) must NOT block matching when show_year is None.
    # Also ensure an override keyed to 2007 does NOT accidentally match via fallback to media.year.
    mgr_air = MatchOverrideManager(tmp_path / "air_year_overrides.json")
    mgr_air.upsert_override(
        media_type="episode",
        match_title="Some Show",
        match_year=2007,
        ids={"tvdb": 111},
    )
    mgr_air.upsert_override(
        media_type="episode",
        match_title="Some Show",
        match_year=2006,
        ids={"tvdb": 222},
    )
    ep = ParsedMedia(
        event="media.scrobble",
        username="viewer",
        media_type="episode",
        title="Ep",
        show_title="Some Show",
        year=2007,
        show_year=None,
        season=1,
        episode=2,
    )
    _, hit = mgr_air.apply_to_media(ep, record_hit=False)
    assert hit is None


@pytest.mark.asyncio
async def test_anime_resolver_uses_show_scoped_override_ids(tmp_path: Path) -> None:
    mgr = MatchOverrideManager(tmp_path / "match_overrides.json")
    mgr.upsert_override(
        media_type="episode",
        match_title="Odd Anime Title",
        match_year=2024,
        ids={"anilist": 12345, "mal": 54321},
    )
    mock_anilist = AsyncMock()
    mock_anilist.get_media_by_id = AsyncMock(
        return_value={"title_preferred": "Odd Anime Title", "idMal": 54321, "format": "TV", "episodes": 12}
    )
    resolver = AnimeResolver(
        anilist_client=mock_anilist,
        cache_file=tmp_path / "anime_cache.json",
        match_override_mgr=mgr,
    )
    media = ParsedMedia(
        event="media.scrobble",
        username="viewer",
        media_type="episode",
        title="Ep 1",
        show_title="Odd Anime Title",
        show_year=2024,
        season=1,
        episode=1,
    )
    result = await resolver.resolve(media)
    assert result is not None
    assert result["anilist_id"] == 12345
    assert result["mal_id"] == 54321
    assert result["source"] == "direct_id"


def test_reverse_sync_row_enrichment(tmp_path: Path) -> None:
    mgr = MatchOverrideManager(tmp_path / "match_overrides.json")
    mgr.upsert_override(
        media_type="episode",
        match_title="Friday Night Lights",
        server_type="plex",
        match_year=2006,
        ids={"imdb": "tt0758745", "tvdb": 79480},
        override_show_year=2006,
    )
    row = {
        "show_title": "Friday Night Lights",
        "show_year": 2006,
        "year": 2007,
        "series_ids": {},
        "season": 1,
        "episode": 1,
    }
    enriched = mgr.apply_to_library_row("episode", "plex", row)
    assert enriched["series_ids"] == {"imdb": "tt0758745", "tvdb": 79480}
    assert row["series_ids"] == {}


@pytest.mark.asyncio
async def test_fix_match_remember_enriches_next_episode_and_respects_incognito(
    runtime, monkeypatch, offline_anime_resolution
) -> None:
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "ov-secret")
    monkeypatch.setattr(runtime.simkl, "is_enabled", lambda: True)
    monkeypatch.setattr(runtime.simkl, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.trakt, "is_enabled", lambda: True)
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    headers = {"x-webhook-secret": "ov-secret"}

    simkl_mock = AsyncMock(return_value={"status": "success", "code": 200})
    trakt_mock = AsyncMock(return_value={"status": "success", "code": 200})
    monkeypatch.setattr(runtime, "get_cached_trakt_profile", AsyncMock(return_value={"username": "viewer"}))

    with (
        patch.object(runtime.simkl, "sync_history", simkl_mock),
        patch.object(runtime.simkl, "scrobble_stop", simkl_mock),
        patch.object(runtime.trakt, "scrobble_stop", trakt_mock),
        patch.object(runtime.trakt, "get_user_settings", AsyncMock(return_value={"user": {"username": "viewer"}})),
        patch.object(runtime, "execute_multi_tracker_dispatch", AsyncMock(return_value=None)),
    ):
        async with make_async_test_client(runtime.app) as client:
            # 1. Fix Match with remember_mapping=True
            res = await client.post(
                "/api/scrobble/manual",
                headers=headers,
                json={
                    "action": "watched",
                    "media_type": "episode",
                    "title": "Nevermind",
                    "show_title": "Friday Night Lights",
                    "show_year": 2006,
                    "original_show_title": "Friday Night Lights",
                    "original_show_year": 2006,
                    "match_server_type": "plex",
                    "season": 1,
                    "episode": 11,
                    "show_ids": {"imdb": "tt0758745", "tvdb": 79480},
                    "trackers": ["simkl"],
                    "remember_mapping": True,
                },
            )
            assert res.status_code == 200
            body = res.json()
            assert body["match_override_saved"] is True
            assert body["match_override_id"]

            # 2. Next episode arrives without IDs; process_media_event enriches show_ids.
            next_ep = ParsedMedia(
                event="media.scrobble",
                username="viewer",
                media_type="episode",
                title="What to Do While You're Waiting",
                show_title="Friday Night Lights",
                show_year=2006,
                season=1,
                episode=12,
                progress=100.0,
                server_type="plex",
            )
            await runtime.process_media_event(next_ep, endpoint_name="webhook")
            assert trakt_mock.await_count >= 1
            sent_payload = trakt_mock.await_args_list[-1].args[0]
            assert sent_payload["show"]["ids"] == {"imdb": "tt0758745", "tvdb": 79480}
            assert "ids" not in sent_payload.get("episode", {})

            # 3. Active Incognito pause prevents Fix Match from saving an override
            #    and does not bump hit_count/last_applied_at on existing overrides.
            before_hit = runtime.match_override_mgr.get_override(body["match_override_id"])
            assert before_hit is not None
            prev_hits = before_hit["hit_count"]
            prev_applied_at = before_hit["last_applied_at"]

            runtime.incognito_mgr.activate_pause("global", duration_seconds=3600)
            inc_ep = ParsedMedia(
                event="media.scrobble",
                username="viewer",
                media_type="episode",
                title="Private Episode",
                show_title="Friday Night Lights",
                show_year=2006,
                season=1,
                episode=13,
                progress=100.0,
                server_type="plex",
            )
            await runtime.process_media_event(inc_ep, endpoint_name="webhook")
            after_hit = runtime.match_override_mgr.get_override(body["match_override_id"])
            assert after_hit is not None
            assert after_hit["hit_count"] == prev_hits
            assert after_hit["last_applied_at"] == prev_applied_at

            inc_res = await client.post(
                "/api/scrobble/manual",
                headers=headers,
                json={
                    "action": "watched",
                    "media_type": "movie",
                    "title": "Secret Movie",
                    "year": 2025,
                    "ids": {"tmdb": 55555},
                    "trackers": ["trakt"],
                    "remember_mapping": True,
                },
            )
            assert inc_res.status_code == 200
            assert inc_res.json()["status"] == "skipped"
            assert runtime.match_override_mgr.find_match(media_type="movie", title="Secret Movie", year=2025) is None


@pytest.mark.asyncio
async def test_match_override_admin_routes_and_backup_roundtrip(runtime, monkeypatch) -> None:
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "ov-admin-secret")
    admin_headers = {"x-webhook-secret": "ov-admin-secret"}

    assert "data/match_overrides.json" in BACKUP_FILES

    async with make_async_test_client(runtime.app) as client:
        # Unauthenticated requests rejected with 401.
        assert (await client.get("/api/match-overrides")).status_code == 401
        assert (
            await client.post(
                "/api/match-overrides",
                json={"media_type": "movie", "match_title": "Nope", "ids": {"tmdb": 1}},
            )
        ).status_code == 401

        # Demo mode returns synthetic overrides without requiring admin auth.
        demo_res = await client.get("/api/match-overrides?demo=true")
        assert demo_res.status_code == 200
        assert demo_res.json()["total"] >= 1

        # Admin CRUD lifecycle.
        create_res = await client.post(
            "/api/match-overrides",
            headers=admin_headers,
            json={
                "media_type": "movie",
                "match_title": "Heat",
                "match_year": 1995,
                "ids": {"imdb": "tt0113277", "tmdb": 949},
            },
        )
        assert create_res.status_code == 200
        ov_id = create_res.json()["override"]["id"]

        list_res = await client.get("/api/match-overrides", headers=admin_headers)
        assert list_res.status_code == 200
        assert any(item["id"] == ov_id for item in list_res.json()["overrides"])

        # Backup archive contains data/match_overrides.json.
        backup_res = await client.get("/api/backup", headers=admin_headers)
        assert backup_res.status_code == 200
        with zipfile.ZipFile(io.BytesIO(backup_res.content), "r") as zf:
            assert "data/match_overrides.json" in zf.namelist()
            saved_doc = json.loads(zf.read("data/match_overrides.json").decode("utf-8"))
            assert saved_doc["version"] == 1
            assert any(item["id"] == ov_id for item in saved_doc["overrides"])

        # Delete override and confirm 404 on repeat delete.
        del_res = await client.delete(f"/api/match-overrides/{ov_id}", headers=admin_headers)
        assert del_res.status_code == 200
        assert (await client.delete(f"/api/match-overrides/{ov_id}", headers=admin_headers)).status_code == 404
        assert runtime.match_override_mgr.get_override(ov_id) is None

        # Restore archive via BackupManager and verify in-memory state reloads.
        backup_mgr = runtime._backup_manager()
        files, _, _, targets = backup_mgr.stage_restore(backup_res.content, "")
        digest = backup_mgr.content_digest(files)
        await backup_mgr.apply_restore(files, targets, digest)
        restored_ov = runtime.match_override_mgr.get_override(ov_id)
        assert restored_ov is not None
        assert restored_ov["match_title"] == "Heat"
        assert restored_ov["ids"] == {"imdb": "tt0113277", "tmdb": 949}
