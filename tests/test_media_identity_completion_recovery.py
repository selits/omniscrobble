"""Deterministic regression tests for media identity resolution and completion recovery.

Covers the sanitized Zathura incident fixture (`Zathura.A.Space.Adventure.2005.1080p.BluRay.x265-RARBG`)
across release-title normalization, match override stale-ID replacement, Plex/Trakt identity resolution,
Simkl concurrent observation correlation, definite rejection retention parity, and safe
`scrobble_stop` -> `sync_history` repair with preserved `watched_at`.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from app.clients.simkl_client import SimklClient
from app.media_identity import normalize_release_title
from app.plex_parser import ParsedMedia
from app.services.identity_resolver import MediaIdentityResolver
from app.services.match_override_manager import MatchOverrideManager
from app.services.queue_manager import QueueManager
from app.services.result_normalizer import is_definite_identity_rejection, simkl_history_result

INCIDENT_TITLE = "Zathura.A.Space.Adventure.2005.1080p.BluRay.x265-RARBG"
INCIDENT_YEAR = 2005
CANONICAL_TITLE = "Zathura: A Space Adventure"
CANONICAL_IDS = {"imdb": "tt0406375", "tmdb": 6795}
STALE_IDS = {"imdb": "tt9999999", "tmdb": 999999}
WATCHED_AT = "2027-01-01T02:26:01+00:00"


def _incident_media(*, ids: dict | None = None, title: str = INCIDENT_TITLE, year: int | None = INCIDENT_YEAR):
    return ParsedMedia(
        event="media.stop",
        username="viewer",
        media_type="movie",
        title=title,
        year=year,
        progress=95.0,
        duration_ms=6_000_000,
        view_offset_ms=5_700_000,
        server_type="plex",
        rating_key="12345",
        ids=dict(ids or {}),
        raw_payload={"Server": {"uuid": "srv-alpha"}, "Metadata": {"ratingKey": "12345"}},
    )


# --- ID-01 / ID-06: Conservative release-title normalization ---


def test_normalize_release_title_for_incident_fixture() -> None:
    title, year, normalized = normalize_release_title(INCIDENT_TITLE, None)
    assert normalized is True
    assert title == "Zathura A Space Adventure"
    assert year == 2005


@pytest.mark.parametrize(
    "raw_title,explicit_year",
    [
        ("Blade Runner 2049", 2017),
        ("2001: A Space Odyssey", 1968),
        ("3:10 to Yuma", 2007),
        ("Se7en", 1995),
        ("1917", 2019),
        ("Parasite", 2019),
        ("Charlotte's Web 2", 2003),
        ("The Web of Fear", 1968),
        ("Spider-Man: Web of Shadows", 2008),
        ("A Proper Man", 2020),
        ("The Extended Family", 2023),
        (CANONICAL_TITLE, 2005),
    ],
)
def test_normalize_release_title_preserves_normal_titles(raw_title: str, explicit_year: int) -> None:
    title, year, normalized = normalize_release_title(raw_title, explicit_year)
    assert normalized is False
    assert title == raw_title
    assert year == explicit_year


def test_normalize_release_title_preserves_numeric_movie_before_tags() -> None:
    title, year, normalized = normalize_release_title("1917.1080p.BluRay.x264-GROUP", 2019)
    assert normalized is True
    assert title == "1917"
    assert year == 2019


# --- ID-05: Match override replaces stale/conflicting IDs instead of merging ---


def test_match_override_replaces_stale_movie_ids(tmp_path: Path) -> None:
    mgr = MatchOverrideManager(tmp_path / "overrides.json")
    mgr.upsert_override(
        media_type="movie",
        server_type="plex",
        match_title=INCIDENT_TITLE,
        match_year=INCIDENT_YEAR,
        ids=CANONICAL_IDS,
        override_title=CANONICAL_TITLE,
        override_year=INCIDENT_YEAR,
    )
    media = _incident_media(ids={"imdb": "tt0000000", "tvdb": 12345})
    enriched, applied = mgr.apply_to_media(media, record_hit=False)
    assert applied is not None
    assert enriched.ids == CANONICAL_IDS
    assert "tvdb" not in enriched.ids
    assert enriched.title == CANONICAL_TITLE


def test_match_override_replaces_stale_episode_show_ids_without_leaking(tmp_path: Path) -> None:
    mgr = MatchOverrideManager(tmp_path / "overrides.json")
    mgr.upsert_override(
        media_type="episode",
        server_type="plex",
        match_title="Example Show",
        match_year=2020,
        ids={"tvdb": 77777, "tmdb": 88888},
        ids_scope="show",
    )
    ep = ParsedMedia(
        event="media.scrobble",
        username="viewer",
        media_type="episode",
        title="Pilot",
        show_title="Example Show",
        show_year=2020,
        year=2021,  # episode air year differs from show premiere year
        season=1,
        episode=1,
        server_type="plex",
        ids={"imdb": "tt1111111"},
        show_ids={"tvdb": 11111, "imdb": "tt9999999"},
    )
    enriched, applied = mgr.apply_to_media(ep, record_hit=False)
    assert applied is not None
    assert enriched.show_ids == {"tvdb": 77777, "tmdb": 88888}
    assert enriched.ids == {"imdb": "tt1111111"}
    assert enriched.show_year == 2020


# --- ID-01 / ID-02 / ID-03 / ID-04 / ID-08: Shared MediaIdentityResolver ---


@pytest.mark.asyncio
async def test_identity_resolver_uses_plex_api_when_ids_missing() -> None:
    plex = MagicMock()
    plex.is_configured.return_value = True
    plex.get_item_metadata = AsyncMock(
        return_value=(
            "srv-alpha",
            {
                "rating_key": "12345",
                "media_type": "movie",
                "title": CANONICAL_TITLE,
                "year": INCIDENT_YEAR,
                "ids": CANONICAL_IDS,
            },
        )
    )
    resolver = MediaIdentityResolver(plex_client=plex)
    resolved = await resolver.resolve(_incident_media())
    assert resolved.title == CANONICAL_TITLE
    assert resolved.ids == CANONICAL_IDS
    assert resolved._identity_state == "verified"
    assert resolved._identity_source == "plex_api"
    assert resolved._raw_observed_title == INCIDENT_TITLE
    plex.get_item_metadata.assert_awaited_once_with("12345")

    # Second call for same server instance hits cache (no extra Plex request).
    resolved2 = await resolver.resolve(_incident_media())
    assert resolved2.ids == CANONICAL_IDS
    plex.get_item_metadata.assert_awaited_once()


@pytest.mark.asyncio
async def test_identity_resolver_skips_network_when_valid_ids_present() -> None:
    plex = MagicMock()
    plex.is_configured.return_value = True
    plex.get_item_metadata = AsyncMock()
    trakt = MagicMock()
    trakt.is_authenticated.return_value = True
    trakt.search_movie = AsyncMock()

    resolver = MediaIdentityResolver(plex_client=plex, trakt_client=trakt)
    resolved = await resolver.resolve(_incident_media(title=CANONICAL_TITLE, ids=CANONICAL_IDS))
    assert resolved._identity_state == "verified"
    assert resolved._identity_source == "webhook_ids"
    plex.get_item_metadata.assert_not_awaited()
    trakt.search_movie.assert_not_awaited()


@pytest.mark.asyncio
async def test_identity_resolver_rejects_mismatched_plex_server_uuid() -> None:
    plex = MagicMock()
    plex.is_configured.return_value = True
    plex.get_item_metadata = AsyncMock(
        return_value=(
            "srv-other",
            {
                "rating_key": "12345",
                "media_type": "movie",
                "title": "Wrong Movie",
                "year": 2005,
                "ids": {"imdb": "tt0000001"},
            },
        )
    )
    resolver = MediaIdentityResolver(plex_client=plex)
    resolved = await resolver.resolve(_incident_media())
    assert resolved.title == INCIDENT_TITLE
    assert resolved.ids == {}
    assert resolved._identity_state == "unresolved"


@pytest.mark.asyncio
async def test_identity_resolver_trakt_search_exact_vs_ambiguous() -> None:
    trakt = MagicMock()
    trakt.is_authenticated.return_value = True
    trakt.search_movie = AsyncMock(
        return_value=[{"movie": {"title": CANONICAL_TITLE, "year": INCIDENT_YEAR, "ids": CANONICAL_IDS}}]
    )
    resolver = MediaIdentityResolver(trakt_client=trakt)
    resolved = await resolver.resolve(_incident_media())
    assert resolved.title == CANONICAL_TITLE
    assert resolved.ids == CANONICAL_IDS
    assert resolved._identity_source == "trakt_search"

    # Ambiguous multiple same-title/year results must never guess.
    trakt_amb = MagicMock()
    trakt_amb.is_authenticated.return_value = True
    trakt_amb.search_movie = AsyncMock(
        return_value=[
            {"movie": {"title": CANONICAL_TITLE, "year": 2005, "ids": {"imdb": "tt0406375"}}},
            {"movie": {"title": CANONICAL_TITLE, "year": 2005, "ids": {"imdb": "tt0999999"}}},
        ]
    )
    resolver_amb = MediaIdentityResolver(trakt_client=trakt_amb)
    amb_result = await resolver_amb.resolve(_incident_media())
    assert amb_result.ids == {}
    assert amb_result._identity_state == "ambiguous"


# --- DEL-02 / DEL-03: Simkl concurrent observation correlation ---


@pytest.mark.asyncio
async def test_simkl_concurrent_history_observations_do_not_cross_corrupt(tmp_path: Path) -> None:
    client = SimklClient(client_id="cid", tokens_file=tmp_path / "simkl.json")
    client.save_tokens({"access_token": "tok"})
    gate_first = asyncio.Event()
    gate_second = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        body = request.content.decode()
        if "tt0406375" in body:
            await gate_first.wait()
            return httpx.Response(201, json={"added": {"movies": 1}, "not_found": {"movies": []}})
        gate_second.set()
        return httpx.Response(201, json={"added": {"movies": 0}, "not_found": {"movies": [{"title": "Bad"}]}})

    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        good_media = _incident_media(title=CANONICAL_TITLE, ids=CANONICAL_IDS)
        bad_media = _incident_media(title=INCIDENT_TITLE, ids=STALE_IDS)
        t1 = asyncio.create_task(client.sync_history(good_media, watched_at=WATCHED_AT))
        await asyncio.sleep(0)
        t2 = asyncio.create_task(client.sync_history(bad_media, watched_at=WATCHED_AT))
        await gate_second.wait()
        await asyncio.sleep(0)
        gate_first.set()
        r1, r2 = await asyncio.gather(t1, t2)
    finally:
        await client._client.aclose()

    assert r1["item_confirmed"] is True
    assert r2["item_confirmed"] is False
    assert r2["reason"] == "not_found"
    observations = client.get_delivery_observations()
    assert len(observations) == 2
    confirmed_obs = [o for o in observations if o.get("item_confirmed") is True]
    rejected_obs = [o for o in observations if o.get("item_confirmed") is False]
    assert len(confirmed_obs) == 1
    assert len(rejected_obs) == 1
    assert rejected_obs[0]["reason"] == "not_found"


# --- DEL-01 / DEL-05 / SYS-03: Definite rejection classification, retention & repair ---


def test_is_definite_identity_rejection_distinguishes_outcomes() -> None:
    assert is_definite_identity_rejection({"status": 404, "error": "item_not_found"}) is True
    assert is_definite_identity_rejection({"status": 422, "error": "Trakt did not match the watched item."}) is True
    simkl_nf = simkl_history_result({"status": "success", "data": {"added": {}, "not_found": {"movies": [{}]}}})
    assert is_definite_identity_rejection(simkl_nf) is True

    # Non-identity failures must never be classified as identity repair.
    assert is_definite_identity_rejection({"status": 401, "error": "unauthorized"}) is False
    assert is_definite_identity_rejection({"status": 429, "error": "rate_limited"}) is False
    assert is_definite_identity_rejection({"status": 503, "error": "service unavailable"}) is False
    assert is_definite_identity_rejection({"status": "error", "error": "timeout"}) is False
    assert is_definite_identity_rejection({"status": "error", "error": "interrupted", "interrupted": True}) is False


@pytest.mark.asyncio
async def test_retention_parity_and_scrobble_stop_to_sync_history_repair(tmp_path: Path) -> None:
    qm = QueueManager(tmp_path / "queue.db")
    bad_media = _incident_media(ids=STALE_IDS)
    good_media = _incident_media(title=CANONICAL_TITLE, ids=CANONICAL_IDS)

    # 1. Primary Trakt scrobble_stop HTTP 404
    with qm.reserve_live_completion(
        "scrobble_stop",
        bad_media.to_trakt_scrobble_payload(),
        bad_media,
        username="default",
        event_id="evt-zathura",
        watched_at=WATCHED_AT,
    ) as trakt_id:
        retry_trakt = qm.finish_live_completion(
            "scrobble_stop",
            trakt_id,
            {"status": 404, "error": "item_not_found"},
            retain_rejection=True,
        )
    assert retry_trakt is not None and retry_trakt.state == "failed"

    # 2. Simkl HTTP 201 with item-level not_found via send_simkl_completion
    async def simkl_send() -> dict:
        return simkl_history_result(
            {
                "status": "success",
                "data": {"added": {"movies": 0}, "not_found": {"movies": [{"title": INCIDENT_TITLE}]}},
            }
        )

    _, retry_simkl = await qm.send_simkl_completion(
        bad_media,
        simkl_send,
        native_stop=False,
        watched_at=WATCHED_AT,
        event_id="evt-zathura",
    )
    assert retry_simkl is not None and retry_simkl.state == "failed"

    # 3. Household Trakt HTTP 422 no-match
    with qm.reserve_live_completion(
        "sync_history",
        bad_media.to_trakt_history_payload(watched_at=WATCHED_AT),
        bad_media,
        username="partner_a",
        event_id="evt-zathura",
        watched_at=WATCHED_AT,
        household=True,
    ) as hh_id:
        retry_hh = qm.finish_live_completion(
            "sync_history",
            hh_id,
            {"status": 422, "error": "Trakt did not match the watched item."},
            retain_rejection=True,
        )
    assert retry_hh is not None and retry_hh.state == "failed"

    # All 3 rows stay SQLite status='failed' (v4.8.0 compatible) and inspect as 'repair_required'.
    repair_items = qm.list_inspectable_items("repair_required", limit=10, offset=0)
    assert len(repair_items) == 3
    assert all(item["status"] == "failed" for item in repair_items)
    stalled = qm.get_stalled_counts()
    assert stalled["repair_required"] == 3
    assert stalled["confirm_required"] == 0
    assert stalled["total"] == 3

    # Blind retry is blocked.
    assert qm.retry_failed_item(trakt_id, "evt-zathura") == "repair_required"
    assert qm.retry_failed_item(trakt_id, "evt-zathura", confirm_duplicate_history=True) == "repair_required"

    # Repairing with unchanged bad identity is rejected.
    assert qm.repair_failed_item(trakt_id, media=bad_media, event_id="evt-zathura") == "unchanged_identity"

    # Repairing with verified canonical identity converts scrobble_stop -> sync_history preserving watched_at.
    assert qm.repair_failed_item(trakt_id, media=good_media, event_id="evt-zathura") == "queued"
    repaired_trakt = qm.get_item(trakt_id, include_eligibility=True)
    assert repaired_trakt["status"] == "pending"
    assert repaired_trakt["event_type"] == "sync_history"
    assert repaired_trakt["payload"]["movies"][0]["watched_at"] == WATCHED_AT
    assert repaired_trakt["payload"]["movies"][0]["title"] == CANONICAL_TITLE
    assert repaired_trakt["payload"]["movies"][0]["ids"] == CANONICAL_IDS

    # Repairing Simkl & household preserves watched_at and destinations.
    assert qm.repair_failed_item(retry_simkl.item_id, media=good_media, event_id="evt-zathura") == "queued"
    repaired_simkl = qm.get_item(retry_simkl.item_id, include_eligibility=True)
    assert repaired_simkl["status"] == "pending"
    assert repaired_simkl["event_type"] == "simkl_sync_history"
    assert repaired_simkl["payload"]["watched_at"] == WATCHED_AT
    assert repaired_simkl["payload"]["media"]["ids"] == CANONICAL_IDS

    assert qm.repair_failed_item(hh_id, media=good_media, event_id="evt-zathura") == "queued"
    repaired_hh = qm.get_item(hh_id, include_eligibility=True)
    assert repaired_hh["username"] == "partner_a"
    assert repaired_hh["payload"]["movies"][0]["watched_at"] == WATCHED_AT
    assert repaired_hh["payload"]["movies"][0]["ids"] == CANONICAL_IDS


# --- Phase 3: Queue HTTP routes, auth, repair endpoint & Fix Match reconciliation ---


@pytest.mark.asyncio
async def test_queue_repair_routes_auth_and_conversion(runtime, monkeypatch) -> None:
    from httpx import ASGITransport, AsyncClient

    bad_media = _incident_media(ids=STALE_IDS)
    with runtime.queue_mgr.reserve_live_completion(
        "scrobble_stop",
        bad_media.to_trakt_scrobble_payload(),
        bad_media,
        username="default",
        event_id="evt-route-repair",
        watched_at=WATCHED_AT,
    ) as trakt_id:
        runtime.queue_mgr.finish_live_completion(
            "scrobble_stop",
            trakt_id,
            {"status": 404, "error": "item_not_found"},
            retain_rejection=True,
        )

    transport = ASGITransport(app=runtime.app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Anonymous access rejected (SEC-02).
        monkeypatch.setattr(runtime, "is_admin_request", lambda _req: False)
        unauth = await client.get("/api/queue/items?status=repair_required")
        assert unauth.status_code == 401

        monkeypatch.setattr(runtime, "is_admin_request", lambda _req: True)
        listed = await client.get("/api/queue/items?status=repair_required")
        assert listed.status_code == 200
        items = listed.json()["items"]
        assert len(items) == 1
        assert items[0]["id"] == trakt_id
        assert items[0]["status"] == "repair_required"
        assert items[0]["can_repair"] is True
        assert items[0]["can_retry"] is False
        assert items[0]["watched_at"] == WATCHED_AT

        # Blind retry is blocked with 409.
        retry_res = await client.post(
            f"/api/queue/items/{trakt_id}/retry",
            json={"confirm_duplicate_history": True},
        )
        assert retry_res.status_code == 409

        # Unchanged identity repair rejected with 409.
        unchanged_res = await client.post(
            f"/api/queue/items/{trakt_id}/repair",
            json={
                "media_type": "movie",
                "title": INCIDENT_TITLE,
                "year": INCIDENT_YEAR,
                "ids": STALE_IDS,
            },
        )
        assert unchanged_res.status_code == 409

        # Valid canonical repair converts scrobble_stop -> sync_history with preserved watched_at.
        repair_res = await client.post(
            f"/api/queue/items/{trakt_id}/repair",
            json={
                "media_type": "movie",
                "title": CANONICAL_TITLE,
                "year": INCIDENT_YEAR,
                "ids": CANONICAL_IDS,
            },
        )
        assert repair_res.status_code == 200
        body = repair_res.json()
        assert body["status"] == "queued"
        assert body["event_type"] == "sync_history"

        stored = runtime.queue_mgr.get_item(trakt_id)
        assert stored["status"] == "pending"
        assert stored["event_type"] == "sync_history"
        assert stored["payload"]["movies"][0]["watched_at"] == WATCHED_AT
        assert stored["payload"]["movies"][0]["ids"] == CANONICAL_IDS


@pytest.mark.asyncio
async def test_resolve_repaired_event_items_is_destination_scoped(tmp_path: Path) -> None:
    qm = QueueManager(tmp_path / "queue.db")
    bad_media = _incident_media(ids=STALE_IDS)

    with qm.reserve_live_completion(
        "scrobble_stop",
        bad_media.to_trakt_scrobble_payload(),
        bad_media,
        username="default",
        event_id="evt-resolve",
        watched_at=WATCHED_AT,
    ) as trakt_id:
        qm.finish_live_completion("scrobble_stop", trakt_id, {"status": 404, "error": "item_not_found"})

    async def simkl_nf() -> dict:
        return simkl_history_result(
            {"status": "success", "data": {"added": {}, "not_found": {"movies": [{"title": INCIDENT_TITLE}]}}}
        )

    _, simkl_retry = await qm.send_simkl_completion(
        bad_media, simkl_nf, native_stop=False, watched_at=WATCHED_AT, event_id="evt-resolve"
    )
    assert simkl_retry is not None

    with qm.reserve_live_completion(
        "sync_history",
        bad_media.to_trakt_history_payload(watched_at=WATCHED_AT),
        bad_media,
        username="partner_a",
        event_id="evt-resolve",
        watched_at=WATCHED_AT,
        household=True,
    ) as hh_id:
        qm.finish_live_completion(
            "sync_history", hh_id, {"status": 422, "error": "Trakt did not match the watched item."}
        )

    # Resolving only primary Trakt leaves Simkl and household rows intact.
    assert qm.resolve_repaired_event_items("evt-resolve", trackers={"trakt"}, include_household=False) == 1
    assert qm.get_item(trakt_id) is None
    assert qm.get_item(simkl_retry.item_id) is not None
    assert qm.get_item(hh_id) is not None

    # Resolving Simkl + household clears the remaining two rows.
    assert qm.resolve_repaired_event_items("evt-resolve", trackers={"simkl"}, include_household=True) == 2
    assert qm.get_item(simkl_retry.item_id) is None
    assert qm.get_item(hh_id) is None


# --- Code Review Regression Tests ---


@pytest.mark.asyncio
async def test_identity_resolver_cancelled_leader_does_not_deadlock_waiter() -> None:
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_meta(_rk: str):
        started.set()
        await release.wait()
        return ("srv-alpha", {"media_type": "movie", "title": CANONICAL_TITLE, "year": 2005, "ids": CANONICAL_IDS})

    plex = MagicMock()
    plex.is_configured.return_value = True
    plex.get_item_metadata = AsyncMock(side_effect=slow_meta)
    resolver = MediaIdentityResolver(plex_client=plex, timeout_seconds=5.0)
    media = _incident_media()

    leader = asyncio.create_task(resolver.resolve(media))
    await started.wait()
    waiter = asyncio.create_task(resolver.resolve(media))
    await asyncio.sleep(0)
    leader.cancel()
    with pytest.raises(asyncio.CancelledError):
        await leader
    result = await asyncio.wait_for(waiter, timeout=1.0)
    assert result._identity_state == "unresolved"


@pytest.mark.asyncio
async def test_repair_guards_confirm_required_and_preserves_episode_show_ids(tmp_path: Path) -> None:
    qm = QueueManager(tmp_path / "queue.db")
    bad_media = _incident_media(ids=STALE_IDS)

    # Uncertain 5xx failure must NOT bypass confirm_duplicate_history via repair_failed_item.
    with qm.reserve_live_completion(
        "sync_history",
        bad_media.to_trakt_history_payload(watched_at=WATCHED_AT),
        bad_media,
        username="default",
        event_id="evt-uncertain",
        watched_at=WATCHED_AT,
    ) as uncertain_id:
        qm.finish_live_completion("sync_history", uncertain_id, {"status": 503, "error": "service unavailable"})

    good_media = _incident_media(title=CANONICAL_TITLE, ids=CANONICAL_IDS)
    assert qm.repair_failed_item(uncertain_id, media=good_media, event_id="evt-uncertain") == "confirmation_required"
    assert (
        qm.repair_failed_item(uncertain_id, media=good_media, event_id="evt-uncertain", confirm_duplicate_history=True)
        == "queued"
    )

    # Simkl episode repair preserves show_ids and ids_scope.
    ep_bad = ParsedMedia(
        event="media.scrobble",
        username="default",
        media_type="episode",
        title="Ep 1",
        show_title="Wrong Show",
        show_year=2020,
        season=1,
        episode=1,
        ids={},
        show_ids={},
        ids_scope="show",
    )

    async def simkl_nf() -> dict:
        return simkl_history_result(
            {"status": "success", "data": {"added": {}, "not_found": {"shows": [{"title": "Wrong Show"}]}}}
        )

    _, simkl_ep_retry = await qm.send_simkl_completion(
        ep_bad, simkl_nf, native_stop=False, watched_at=WATCHED_AT, event_id="evt-ep"
    )
    assert simkl_ep_retry is not None
    ep_good = ep_bad.model_copy(update={"show_title": "Right Show", "show_ids": {"tvdb": 54321}, "ids_scope": "show"})
    assert qm.repair_failed_item(simkl_ep_retry.item_id, media=ep_good, event_id="evt-ep") == "queued"
    repaired = qm.get_item(simkl_ep_retry.item_id, include_eligibility=True)
    assert repaired["payload"]["media"]["show_ids"] == {"tvdb": 54321}
    assert repaired["payload"]["media"]["ids_scope"] == "show"
    assert repaired["payload"]["watched_at"] == WATCHED_AT


@pytest.mark.asyncio
async def test_resolve_repaired_event_items_scopes_household_by_user_and_tracker(tmp_path: Path) -> None:
    qm = QueueManager(tmp_path / "queue.db")
    bad_media = _incident_media(ids=STALE_IDS)

    with qm.reserve_live_completion(
        "sync_history",
        bad_media.to_trakt_history_payload(watched_at=WATCHED_AT),
        bad_media,
        username="partner_a",
        event_id="evt-hh-scope",
        watched_at=WATCHED_AT,
        household=True,
    ) as hh_a:
        qm.finish_live_completion(
            "sync_history", hh_a, {"status": 422, "error": "Trakt did not match the watched item."}
        )
    with qm.reserve_live_completion(
        "sync_history",
        bad_media.to_trakt_history_payload(watched_at=WATCHED_AT),
        bad_media,
        username="partner_b",
        event_id="evt-hh-scope",
        watched_at=WATCHED_AT,
        household=True,
    ) as hh_b:
        qm.finish_live_completion(
            "sync_history", hh_b, {"status": 422, "error": "Trakt did not match the watched item."}
        )

    removed = qm.resolve_repaired_event_items(
        "evt-hh-scope",
        trackers=set(),
        include_household=True,
        household_usernames={"partner_a"},
        household_trackers={"trakt"},
    )
    assert removed == 1
    assert qm.get_item(hh_a) is None
    assert qm.get_item(hh_b) is not None


@pytest.mark.asyncio
async def test_repair_route_rejects_episode_without_coords_or_ids(runtime, monkeypatch) -> None:
    from httpx import ASGITransport, AsyncClient

    bad_ep = ParsedMedia(
        event="media.scrobble",
        username="default",
        media_type="episode",
        title="Ep",
        show_title="Show",
        season=1,
        episode=1,
        ids={},
    )
    with runtime.queue_mgr.reserve_live_completion(
        "sync_history",
        bad_ep.to_trakt_history_payload(watched_at=WATCHED_AT),
        bad_ep,
        username="default",
        event_id="evt-ep-val",
        watched_at=WATCHED_AT,
    ) as item_id:
        runtime.queue_mgr.finish_live_completion(
            "sync_history", item_id, {"status": 422, "error": "Trakt did not match the watched item."}
        )

    monkeypatch.setattr(runtime, "is_admin_request", lambda _req: True)
    async with AsyncClient(transport=ASGITransport(app=runtime.app), base_url="http://test") as client:
        res = await client.post(
            f"/api/queue/items/{item_id}/repair",
            json={"media_type": "episode", "title": "Ep", "ids": {}},
        )
        assert res.status_code == 400
