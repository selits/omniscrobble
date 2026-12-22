"""Focused tests for Co-Watch tracker delivery and partner configuration."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.plex_parser import ParsedMedia
from tests.helpers import (
    _ensure_servers_enabled_for_tests,  # noqa: F401
    make_async_test_client,
)

pytestmark = pytest.mark.usefixtures("_ensure_servers_enabled_for_tests")


@pytest.mark.parametrize("provider_status,expected", [(201, "success"), (429, "queued"), (503, "queued")])
@pytest.mark.asyncio
async def test_household_rating_uses_partner_client_and_replays_a_rating(
    runtime, monkeypatch, provider_status, expected
):
    from app.services.queue_manager import process_queue

    primary = runtime.trakt
    monkeypatch.setattr(primary, "sync_ratings", AsyncMock())
    partner = MagicMock()
    partner.is_authenticated.return_value = True
    partner.sync_history = AsyncMock()
    response = (
        {"added": {"movies": 1}} if provider_status == 201 else {"status": provider_status, "error": "HTTP retry"}
    )
    partner.sync_ratings = AsyncMock(return_value=response)
    profile_lookup = MagicMock(return_value=partner)
    monkeypatch.setattr(runtime.user_mgr, "get_client", profile_lookup)
    monkeypatch.setattr(runtime.notifier, "_profile_subscribed", lambda *args: False)
    media = ParsedMedia(
        event="media.rate",
        username="viewer",
        media_type="movie",
        title="Fixture",
        rating=7,
        ids={"trakt": 42},
    )
    event_id = runtime.log_event(media, "rate", {"status": "success"}, cowatch_status={"scheduled": True})
    result = await runtime.execute_cowatch_sync(media, "rate", ["partner"], ["trakt"], event_id=event_id)
    payload = {"movies": [{"title": "Fixture", "rating": 7, "ids": {"trakt": 42}}]}
    assert result == expected
    profile_lookup.assert_called_once_with("partner")
    partner.sync_ratings.assert_awaited_once_with(payload)
    partner.sync_history.assert_not_awaited()
    primary.sync_ratings.assert_not_awaited()
    if expected == "success":
        assert runtime.queue_mgr.get_pending_count() == 0
    else:
        [queued] = runtime.queue_mgr.get_pending()
        assert queued["event_id"] == event_id and queued["username"] == "partner"
        assert queued["event_type"] == "sync_ratings" and queued["payload"] == payload
        partner.sync_ratings.return_value = {"added": {"movies": 1}}
        replay = await process_queue(
            primary,
            runtime.queue_mgr,
            user_mgr=runtime.user_mgr,
            on_result=runtime.record_queue_delivery,
            eligibility_policy=runtime.multi_tracker.eligibility,
        )
        assert replay["succeeded"] == 1
        assert partner.sync_ratings.await_count == 2
        assert runtime.recent_events[0]["cowatch_status"]["status"] == "success"


@pytest.mark.asyncio
async def test_manual_cowatch_history_skips_paused_trakt_before_resolving_profile(runtime, monkeypatch):
    runtime.settings_mgr.set_tracker_enabled("trakt", False)
    lookup = MagicMock()
    monkeypatch.setattr(runtime.user_mgr, "get_client", lookup)
    async with make_async_test_client(runtime.app) as client:
        response = await client.post(
            "/api/cowatch/sync",
            json={"title": "Fixture", "media_type": "movie", "target_user": "partner"},
        )
    assert response.status_code == 200
    assert response.json()["result"] == {"status": "skipped", "reason": "Tracker is paused in global settings."}
    lookup.assert_not_called()
    assert runtime.queue_mgr.get_pending_count() == 0


@pytest.mark.asyncio
async def test_cowatch_fallback_queue_is_linked_and_recoverable(tmp_path, monkeypatch, runtime):
    from app.services.queue_manager import QueueManager, process_queue

    queue = QueueManager(tmp_path / "household.db")
    event = {"event_id": "household-event", "tracker_delivery": {"trakt": "success"}}
    monkeypatch.setattr(runtime, "queue_mgr", queue)
    monkeypatch.setattr(runtime.activity_delivery_mgr, "queue", queue)
    monkeypatch.setattr(runtime.activity_delivery_mgr, "events", [event])
    monkeypatch.setattr(runtime.activity_delivery_mgr, "save_events", MagicMock())
    monkeypatch.setattr(runtime.notifier, "_profile_subscribed", lambda *args: False)
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "test-secret")
    trakt = MagicMock()
    trakt.is_authenticated.return_value = True
    trakt.sync_history = AsyncMock(
        side_effect=[
            {"not_found": {"episodes": [{"ids": {"tvdb": "unknown-episode"}}]}},
            ValueError("Invalid JSON response"),
            {"status": 503, "error": "HTTP 503"},
            {"added": {"episodes": 1}},
        ]
    )
    monkeypatch.setattr(runtime.user_mgr, "get_client", lambda user: trakt)
    monkeypatch.setattr(runtime.user_mgr, "get_tracker_client", lambda user, tracker: None)
    media = ParsedMedia(
        event="media.scrobble",
        username="viewer",
        media_type="episode",
        title="Episode 2",
        show_title="Example Show",
        season=1,
        episode=2,
        ids={"tvdb": "unknown-episode"},
        progress=100,
        server_type="emby",
        raw_payload={"ServerId": "server-id", "UserId": "viewer-id", "PlaySessionId": "session-id"},
    )
    await runtime.execute_cowatch_sync_for_event(media, "mark_watched", ["partner"], "household-event", ["trakt"])
    (item,) = queue.list_inspectable_items("all", limit=10, offset=0)
    item_id = item["id"]
    assert item["event_id"] == "household-event"
    assert item["username"] == "partner"
    assert item["payload"] == trakt.sync_history.await_args_list[1].args[0]
    context = queue.get_operation(item_id).context
    assert context.playback.scoped_key == ("emby", "server-id", "viewer-id", "session-id")
    assert context.provenance.source_profile == "viewer"
    assert context.destinations[0].account == "partner"
    assert "shows" in item["payload"]
    assert event["tracker_delivery"]["trakt"] == "success"
    assert event["cowatch_status"]["status"] == "failed"
    assert item["status"] == "failed"
    assert queue.retry_failed_item(item_id, "household-event") == "confirmation_required"
    # Initial ambiguous fallback must not be automatically replayed.
    await process_queue(trakt, queue, user_mgr=runtime.user_mgr, on_result=runtime.record_queue_delivery)
    assert trakt.sync_history.await_count == 2
    assert queue.retry_failed_item(item_id, "household-event", confirm_duplicate_history=True) == "queued"
    await process_queue(trakt, queue, user_mgr=runtime.user_mgr, on_result=runtime.record_queue_delivery)
    assert queue.get_item(item_id)["status"] == "failed"
    assert event["cowatch_status"]["status"] == "failed"
    detail = next(d for d in event["tracker_delivery_details"].values() if d.get("queue_item_id") == item_id)
    assert detail["state"] == "failed" and detail["category"] == "transient"
    assert event["tracker_delivery"]["trakt"] == "success"

    # Another destination's failure must survive successful Trakt recovery.
    runtime.activity_delivery_mgr.update_cowatch_destination("household-event", "partner:simkl", "failed")
    async with make_async_test_client(runtime.app) as client:
        client.cookies.set("admin_token", "test-secret")
        response = await client.post(
            "/api/events/household-event/retry",
            json={
                "queue_item_id": item_id,
                "confirm_duplicate_history": True,
            },
        )
    assert response.status_code == 200
    await process_queue(trakt, queue, user_mgr=runtime.user_mgr, on_result=runtime.record_queue_delivery)
    assert queue.get_item(item_id)["status"] == "completed"
    assert trakt.sync_history.await_args_list[-1].args[0] == item["payload"]
    assert event["cowatch_status"]["status"] == "partial"
    assert event["tracker_delivery"]["trakt"] == "success"
    runtime.activity_delivery_mgr.update_cowatch_destination("household-event", "partner:simkl", "success")
    assert event["cowatch_status"]["synced"] is True


@pytest.mark.parametrize("fallback", [False, True])
@pytest.mark.asyncio
async def test_household_first_send_recovers_original_profile_and_payload(tmp_path, monkeypatch, runtime, fallback):
    from app.services.queue_manager import QUEUE_CLAIM_LEASE_SECONDS, QueueManager, process_queue

    queue = runtime.queue_mgr
    owner = runtime.trakt
    partner = MagicMock()
    partner.is_authenticated.return_value = True
    profile_lookup = MagicMock(return_value=partner)
    monkeypatch.setattr(runtime.user_mgr, "get_client", profile_lookup)
    monkeypatch.setattr(runtime.user_mgr, "get_tracker_client", lambda *_: None)
    monkeypatch.setattr(owner, "sync_history", AsyncMock())
    monkeypatch.setattr(runtime.notifier, "_profile_subscribed", lambda *_: False)
    media = ParsedMedia(
        event="media.scrobble",
        username="viewer",
        media_type="episode",
        title="Fixture episode",
        show_title="Fixture series",
        season=1,
        episode=2,
        ids={"tvdb": "fixture-id"},
        progress=100,
    )
    event_id = runtime.log_event(media, "mark_watched", {"status": "success"}, cowatch_status={"scheduled": True})
    captured = []

    async def send(payload):
        (item,) = queue.list_inspectable_items("processing", limit=10, offset=0)
        assert item["event_id"] == event_id
        assert item["username"] == "partner"
        assert item["payload"] == payload
        assert queue.claim_pending() == []
        if fallback and "episodes" in payload:
            return {"added": {"episodes": 0}, "not_found": {"episodes": [payload["episodes"][0]]}}
        captured.append((item, queue.backup_snapshot()))
        return {"added": {"episodes": 1}}

    partner.sync_history = AsyncMock(side_effect=send)
    details = []
    outcome = await runtime.execute_cowatch_sync(
        media, "mark_watched", ["partner"], ["trakt"], outcome_details=details, event_id=event_id
    )
    assert outcome == "success", details
    ((item, snapshot),) = captured
    assert partner.sync_history.await_count == (2 if fallback else 1)
    assert queue.list_inspectable_items("all", limit=10, offset=0) == []

    recovered = QueueManager(
        tmp_path / "interrupted-household.db", clock=lambda: item["created_at"] + QUEUE_CLAIM_LEASE_SECONDS
    )
    recovered.restore_snapshot(snapshot)
    event = {
        "event_id": event_id,
        "tracker_delivery": {"trakt": "success"},
        "cowatch_delivery": {"another-partner:trakt": "success"},
    }
    monkeypatch.setattr(runtime.activity_delivery_mgr, "queue", recovered)
    monkeypatch.setattr(runtime.activity_delivery_mgr, "events", [event])
    monkeypatch.setattr(runtime.activity_delivery_mgr, "save_events", MagicMock())
    options = {"user_mgr": runtime.user_mgr, "on_result": runtime.record_queue_delivery}

    assert (
        recovered.get_event_queue_state(event_id, tracker="trakt", exclude_household=True, empty_state="no_owner_queue")
        == "no_owner_queue"
    )
    assert (await process_queue(owner, recovered, **options))["processed"] == 0
    assert event["tracker_delivery"] == {"trakt": "success", "household": "partial"}
    assert event["cowatch_delivery"] == {"another-partner:trakt": "success", "partner:trakt": "failed"}
    assert recovered.retry_failed_item(item["id"], event_id) == "confirmation_required"
    assert recovered.retry_failed_item(item["id"], event_id, True) == "queued"
    partner.sync_history.side_effect = None
    partner.sync_history.return_value = {"added": {"episodes": 1}}
    assert (await process_queue(owner, recovered, **options))["succeeded"] == 1
    partner.sync_history.assert_awaited_with(item["payload"])
    profile_lookup.assert_called_with("partner")
    owner.sync_history.assert_not_awaited()
    assert event["tracker_delivery"] == {"trakt": "success", "household": "success"}
    assert event["cowatch_delivery"] == {"another-partner:trakt": "success", "partner:trakt": "success"}


@pytest.mark.parametrize(
    "response,expected",
    [
        ({"added": {"episodes": 1}, "not_found": {"episodes": [{"ids": {"tvdb": "fixture-id"}}]}}, "success"),
        ({"status": 503, "not_found": {"episodes": [{"ids": {"tvdb": "fixture-id"}}]}}, "failed"),
    ],
)
@pytest.mark.asyncio
async def test_household_episode_fallback_requires_definite_no_add(runtime, monkeypatch, response, expected):
    partner = MagicMock()
    partner.is_authenticated.return_value = True
    partner.sync_history = AsyncMock(return_value=response)
    monkeypatch.setattr(runtime.user_mgr, "get_client", lambda _: partner)
    monkeypatch.setattr(runtime.user_mgr, "get_tracker_client", lambda *_: None)
    media = ParsedMedia(
        event="media.scrobble",
        username="viewer",
        media_type="episode",
        title="Fixture episode",
        show_title="Fixture series",
        season=1,
        episode=2,
        ids={"tvdb": "fixture-id"},
        progress=100,
    )

    assert await runtime.execute_cowatch_sync(media, "mark_watched", ["partner"], ["trakt"]) == expected
    partner.sync_history.assert_awaited_once()


@pytest.mark.asyncio
async def test_household_simkl_first_send_survives_restart_without_using_the_owner(runtime, monkeypatch, tmp_path):
    from app.services.queue_manager import QUEUE_CLAIM_LEASE_SECONDS, QueueManager, process_queue

    queue = runtime.queue_mgr
    owner = runtime.simkl
    owner_send = AsyncMock()
    monkeypatch.setattr(owner, "sync_history", owner_send)
    partner = MagicMock()
    partner.is_enabled.return_value = True
    partner.is_authenticated.return_value = True
    reconnect = MagicMock()
    reconnect.is_enabled.return_value = True
    reconnect.is_authenticated.return_value = False
    resolver = MagicMock(side_effect=lambda _user, tracker: partner if tracker == "simkl" else None)
    monkeypatch.setattr(runtime.user_mgr, "get_tracker_client", resolver)
    monkeypatch.setattr(runtime.notifier, "_profile_subscribed", lambda *_: False)
    runtime.settings_mgr.set_tracker_enabled("simkl", True)

    media = ParsedMedia(
        event="media.scrobble",
        username="viewer",
        media_type="episode",
        title="Fixture episode",
        show_title="Fixture series",
        year=2020,
        season=1,
        episode=2,
        ids={"tvdb": "fixture-id"},
        progress=100,
        raw_payload={"unrelated": "raw data stays out of the retry"},
    )
    event_id = runtime.log_event(media, "mark_watched", {"status": "success"}, cowatch_status={"scheduled": True})
    captured = []

    async def send(parsed, *, watched_at):
        (item,) = queue.list_inspectable_items("processing", limit=10, offset=0)
        assert item["event_type"] == "simkl_sync_history"
        assert item["event_id"] == event_id and item["username"] == "partner"
        assert queue.get_operation(item["id"]).context.destinations[0].account == "partner"
        assert item["payload"]["watched_at"] == watched_at
        assert item["payload"]["media"]["ids"] == parsed.ids
        assert "raw_payload" not in item["payload"]["media"]
        assert queue.claim_pending() == []
        captured.append((item, queue.backup_snapshot()))
        return {"status": "error", "code": 429}

    partner.sync_history = AsyncMock(side_effect=send)
    result = await runtime.execute_cowatch_sync(media, "mark_watched", ["partner"], ["simkl"], event_id=event_id)
    assert result == "queued"
    ((item, snapshot),) = captured
    assert queue.get_item(item["id"])["status"] == "pending"

    recovered = QueueManager(
        tmp_path / "interrupted-household-simkl.db",
        clock=lambda: item["created_at"] + QUEUE_CLAIM_LEASE_SECONDS,
    )
    recovered.restore_snapshot(snapshot)
    event = {
        "event_id": event_id,
        "tracker_delivery": {"simkl": "success", "trakt": "success"},
        "cowatch_delivery": {"partner:trakt": "success"},
    }
    monkeypatch.setattr(runtime.activity_delivery_mgr, "queue", recovered)
    monkeypatch.setattr(runtime.activity_delivery_mgr, "events", [event])
    monkeypatch.setattr(runtime.activity_delivery_mgr, "save_events", MagicMock())
    options = {"simkl_client": owner, "on_result": runtime.record_queue_delivery}

    assert (await process_queue(runtime.trakt, recovered, **options))["processed"] == 0
    assert recovered.retry_failed_item(item["id"], event_id) == "confirmation_required"
    assert event["cowatch_delivery"] == {"partner:trakt": "success", "partner:simkl": "failed"}
    assert recovered.retry_failed_item(item["id"], event_id, True) == "queued"

    # Resolver absence, a primary-client alias, and expired partner credentials must hold the row.
    assert (await process_queue(runtime.trakt, recovered, **options))["processed"] == 0
    resolver.side_effect = None
    for unavailable in (owner, reconnect):
        resolver.return_value = unavailable
        assert (await process_queue(runtime.trakt, recovered, user_mgr=runtime.user_mgr, **options))["processed"] == 0
        assert recovered.get_item(item["id"])["status"] == "pending"
    resolver.return_value = partner
    partner.sync_history.side_effect = None
    partner.sync_history.return_value = {"status": "success"}
    assert (
        await process_queue(
            runtime.trakt,
            recovered,
            user_mgr=runtime.user_mgr,
            eligibility_policy=runtime.multi_tracker.eligibility,
            settings_manager=runtime.settings_mgr,
            **options,
        )
    )["succeeded"] == 1
    resolver.assert_called_with("partner", "simkl")
    assert partner.sync_history.await_count == 2
    resent = partner.sync_history.await_args
    assert resent.kwargs["watched_at"] == item["payload"]["watched_at"]
    assert resent.args[0] == ParsedMedia.model_validate(item["payload"]["media"])
    owner_send.assert_not_awaited()
    assert event["cowatch_delivery"] == {"partner:trakt": "success", "partner:simkl": "success"}
    assert event["tracker_delivery"] == {"trakt": "success", "simkl": "success", "household": "success"}


@pytest.mark.asyncio
async def test_household_simkl_rejects_profile_that_resolves_to_owner_namespace(runtime, monkeypatch):
    partner = MagicMock()
    partner.is_authenticated.return_value = True
    partner.sync_history = AsyncMock(return_value={"status": "success"})
    monkeypatch.setattr(runtime.user_mgr, "get_tracker_client", lambda *_: partner)
    media = ParsedMedia(event="media.scrobble", username="viewer", media_type="movie", title="Fixture", progress=100)

    result = await runtime.execute_cowatch_sync(media, "mark_watched", ["(Default)"], ["simkl"])

    assert result == "skipped"
    partner.sync_history.assert_not_awaited()
    assert runtime.queue_mgr.list_inspectable_items("all", limit=10, offset=0) == []


@pytest.mark.asyncio
async def test_cowatch_trackers_endpoints(runtime):
    """Verify /api/cowatch/trackers status and demo endpoints."""

    client = make_async_test_client(runtime.app)

    # Demo mode
    res_demo = await client.get("/api/cowatch/trackers?demo=true")
    assert res_demo.status_code == 200
    demo_data = res_demo.json()
    assert demo_data["configured"] is True
    assert demo_data["user"] == "demo_partner"
    assert "trakt" in demo_data["trackers"]
    assert "simkl" in demo_data["trackers"]

    # Real mode without partner configured
    with patch.object(runtime.Config, "CO_WATCH_USER", None):
        res_none = await client.get("/api/cowatch/trackers")
        assert res_none.status_code == 200
        assert res_none.json()["configured"] is False

    # Real mode with partner configured
    with patch.object(runtime.Config, "CO_WATCH_USER", "partner_bob"):
        res = await client.get("/api/cowatch/trackers")
        assert res.status_code == 200
        data = res.json()
        assert data["configured"] is True
        assert data["user"] == "partner_bob"
        assert "trackers" in data


@pytest.mark.asyncio
async def test_partner_secondary_tracker_endpoints(tmp_path, monkeypatch, runtime):
    """Verify partner user authentication endpoints for Simkl, AniList, and MAL."""

    client = make_async_test_client(runtime.app)
    monkeypatch.setattr(runtime.user_mgr, "tokens_dir", tmp_path)

    # 1. Partner Simkl endpoints
    with patch("app.clients.simkl_client.SimklClient.get_device_pin", new_callable=AsyncMock) as mock_pin:
        mock_pin.return_value = {"user_code": "ABCD-1234", "verification_url": "https://simkl.com/pin"}
        res = await client.post("/api/simkl/pin?user=partner_test")
        assert res.status_code == 200
        assert res.json()["user_code"] == "ABCD-1234"

    with patch("app.clients.simkl_client.SimklClient.poll_device_pin", new_callable=AsyncMock) as mock_poll:
        mock_poll.return_value = {"result": "OK", "access_token": "simkl_partner_token"}
        res = await client.post("/api/simkl/poll", json={"user_code": "ABCD-1234", "user": "partner_test"})
        assert res.status_code == 200
        assert res.json()["result"] == "OK"

    # Status for partner
    with patch("app.clients.simkl_client.SimklClient.check_connection", new_callable=AsyncMock) as mock_conn:
        mock_conn.return_value = {"status": "connected", "user": "partner_test"}
        res = await client.get("/api/simkl/status?user=partner_test")
        assert res.status_code == 200
        assert res.json()["user"] == "partner_test"

    # Disconnect partner Simkl
    res = await client.post("/api/simkl/disconnect?user=partner_test")
    assert res.status_code == 200
    assert "partner_test" in res.json()["message"]

    # 2. Partner AniList endpoints
    with patch("app.clients.anilist_client.AniListClient.check_connection", new_callable=AsyncMock) as mock_ani_conn:
        mock_ani_conn.return_value = {"status": "connected", "user": "partner_ani_user", "id": 12345}
        res = await client.post("/api/anilist/token", json={"token": "partner_ani_jwt", "user": "partner_test"})
        assert res.status_code == 200
        assert res.json()["status"] == "success"
        assert res.json()["user"] == "partner_ani_user"

    res = await client.post("/api/anilist/disconnect?user=partner_test")
    assert res.status_code == 200

    # 3. Partner MAL endpoints
    with patch("app.clients.mal_client.MyAnimeListClient.check_connection", new_callable=AsyncMock) as mock_mal_conn:
        mock_mal_conn.return_value = {"status": "connected", "user": "partner_mal_user", "id": 67890}
        res = await client.post("/api/mal/token", json={"token": "partner_mal_bearer", "user": "partner_test"})
        assert res.status_code == 200
        assert res.json()["status"] == "success"
        assert res.json()["user"] == "partner_mal_user"

    res = await client.post("/api/mal/disconnect?user=partner_test")
    assert res.status_code == 200


@pytest.mark.asyncio
async def test_execute_cowatch_sync_multi_tracker_dual_dispatch_and_failure_isolation(
    offline_anime_resolution, runtime
):
    """Verify co-watch dual dispatch sends to all authenticated partner trackers and isolates failures."""
    from app.plex_parser import ParsedMedia

    parsed = ParsedMedia(
        username="selits",
        media_type="episode",
        action="scrobble",
        event="media.scrobble",
        title="Severance S02E01",
        show_title="Severance",
        season=2,
        episode=1,
        year=2025,
        progress=100.0,
    )

    partner_trakt_mock = MagicMock()
    partner_trakt_mock.is_authenticated.return_value = True
    partner_trakt_mock.sync_history = AsyncMock(side_effect=Exception("Trakt 500 Server Error"))

    partner_simkl_mock = MagicMock()
    partner_simkl_mock.is_authenticated.return_value = True
    partner_simkl_mock.scrobble_stop = AsyncMock()
    partner_simkl_mock.sync_history = AsyncMock(return_value={"status": "success"})

    partner_ani_mock = MagicMock()
    partner_ani_mock.is_authenticated.return_value = True

    with (
        patch.object(runtime.Config, "CO_WATCH_USER", "partner_charlie"),
        patch.object(runtime.user_mgr, "get_client", return_value=partner_trakt_mock),
        patch.object(
            runtime.user_mgr,
            "get_tracker_client",
            side_effect=lambda u, t: partner_simkl_mock if t == "simkl" else partner_ani_mock,
        ),
    ):
        # Even though Trakt raises an Exception, execute_cowatch_sync should not crash and Simkl should still execute!
        await runtime.execute_cowatch_sync(parsed, "scrobble_stop")

        partner_trakt_mock.sync_history.assert_called_once()
        partner_simkl_mock.scrobble_stop.assert_not_awaited()
        partner_simkl_mock.sync_history.assert_awaited_once()


@pytest.mark.parametrize("paused", [False, True])
@pytest.mark.asyncio
async def test_disconnected_partner_queues_only_eligible_history(runtime, paused):
    from app.services.queue_manager import process_queue

    parsed = ParsedMedia(
        event="media.scrobble",
        username="viewer",
        media_type="episode",
        title="Episode 2",
        show_title="Carrie",
        season=1,
        episode=2,
        ids={"tvdb": 123},
        progress=100,
    )
    if paused:
        runtime.incognito_mgr.activate_pause("global")
    disconnected = MagicMock()
    disconnected.is_authenticated.return_value = False
    other_tracker = MagicMock()
    other_tracker.is_authenticated.return_value = False

    with (
        patch.object(runtime.Config, "CO_WATCH_USER", "partner"),
        patch.object(runtime.user_mgr, "get_client", return_value=disconnected),
        patch.object(runtime.user_mgr, "get_tracker_client", return_value=other_tracker),
        patch.object(runtime.queue_mgr, "enqueue", wraps=runtime.queue_mgr.enqueue) as enqueue,
    ):
        result = await runtime.execute_cowatch_sync(parsed, "mark_watched", targets=["partner"])

    if paused:
        assert result == "skipped"
        enqueue.assert_not_called()
        assert runtime.queue_mgr.get_pending_count() == 0
        return

    assert result == "queued"
    assert runtime.queue_mgr.get_pending_count() == 1
    enqueue.assert_called_once()
    args, kwargs = enqueue.call_args
    assert args[0] == "sync_history"
    assert kwargs["username"] == "partner"
    assert "not authenticated" in kwargs["error"]

    disconnected.is_authenticated.return_value = True
    disconnected.sync_history = AsyncMock(return_value={"added": {"episodes": 1}})
    with patch.object(runtime.user_mgr, "get_client", return_value=disconnected):
        replay = await process_queue(
            runtime.trakt,
            runtime.queue_mgr,
            user_mgr=runtime.user_mgr,
            eligibility_policy=runtime.multi_tracker.eligibility,
        )
    assert replay["succeeded"] == 1
    disconnected.sync_history.assert_awaited_once()


@pytest.mark.parametrize("change", ["none", "pause", "household_rule"])
@pytest.mark.asyncio
async def test_cowatch_trakt_rechecks_eligibility_before_coordinate_fallback(runtime, change):
    parsed = ParsedMedia(
        event="media.scrobble",
        username="viewer",
        media_type="episode",
        title="Carrie S01E02",
        show_title="Carrie",
        season=1,
        episode=2,
        show_year=1976,
        ids={"tvdb": "episode-id"},
        progress=100,
    )
    trakt = MagicMock()
    trakt.is_authenticated.return_value = True
    rule = runtime.household_mgr.add_rule("Test routing rule", ["partner"])

    async def write(payload):
        if "shows" in payload:
            return {"added": {"episodes": 1}, "not_found": {"episodes": []}}
        if change == "pause":
            runtime.settings_mgr.set_tracker_enabled("trakt", False)
        elif change == "household_rule":
            runtime.household_mgr.delete_rule(rule["id"])
        return {"added": {"episodes": 0}, "not_found": {"episodes": [{"ids": {"tvdb": "episode-id"}}]}}

    trakt.sync_history = AsyncMock(side_effect=write)
    details = []
    with (
        patch.object(runtime.Config, "CO_WATCH_USER", ""),
        patch.object(runtime.user_mgr, "get_client", return_value=trakt),
        patch.object(runtime.user_mgr, "get_tracker_client", return_value=None),
    ):
        result = await runtime.execute_cowatch_sync(
            parsed,
            "mark_watched",
            targets=["partner"],
            selected_trackers=["trakt"],
            outcome_details=details,
            revalidate_targets=True,
        )

    if change != "none":
        assert result == "skipped"
        trakt.sync_history.assert_awaited_once()
        assert ("paused" if change == "pause" else "household rules") in details[0]
        assert runtime.queue_mgr.get_pending_count() == 0
        return
    assert result == "success"
    assert trakt.sync_history.await_count == 2
    fallback_payload = trakt.sync_history.await_args_list[1].args[0]
    assert fallback_payload["shows"][0]["title"] == "Carrie"
    assert fallback_payload["shows"][0]["seasons"][0]["episodes"][0]["number"] == 2


@pytest.mark.asyncio
async def test_cowatch_trakt_reports_unmatched_episode_instead_of_success(runtime):
    from app.plex_parser import ParsedMedia

    parsed = ParsedMedia(
        event="media.scrobble",
        username="viewer",
        media_type="episode",
        title="Carrie S01E02",
        show_title="Carrie",
        season=1,
        episode=2,
        ids={"tvdb": "episode-id"},
        progress=100,
    )
    trakt = MagicMock()
    trakt.is_authenticated.return_value = True
    unmatched = {"added": {"episodes": 0}, "not_found": {"episodes": [{"ids": {"tvdb": "episode-id"}}]}}
    trakt.sync_history = AsyncMock(return_value=unmatched)
    details = []
    with (
        patch.object(runtime.Config, "CO_WATCH_USER", "partner"),
        patch.object(runtime.user_mgr, "get_client", return_value=trakt),
        patch.object(runtime.user_mgr, "get_tracker_client", return_value=None),
    ):
        result = await runtime.execute_cowatch_sync(
            parsed,
            "mark_watched",
            targets=["partner"],
            selected_trackers=["trakt"],
            outcome_details=details,
        )

    assert result == "failed"
    assert trakt.sync_history.await_count == 2
    assert "could not match" in details[0]


def test_cowatch_failed_delivery_reason_is_saved_for_activity_details(runtime):

    event = {"event_id": "cowatch-failed-event"}
    with (
        patch.object(runtime.activity_delivery_mgr, "events", [event]),
        patch.object(runtime.activity_delivery_mgr, "save_events"),
    ):
        runtime.update_event_cowatch_status("cowatch-failed-event", "failed", "Trakt could not match this episode.")

    assert event["cowatch_status"]["status"] == "failed"
    assert event["cowatch_status"]["synced"] is False
    assert event["cowatch_status"]["reason"] == "Trakt could not match this episode."
    household_details = event["tracker_delivery_details"]["household"]
    assert household_details["state"] == "failed"
    assert household_details["reason"] == "Trakt could not match this episode."


@pytest.mark.asyncio
async def test_execute_cowatch_sync_uses_anilist_client_for_anilist_progress(runtime):
    from app.plex_parser import ParsedMedia

    parsed = ParsedMedia(
        event="media.scrobble",
        username="viewer",
        media_type="episode",
        title="Episode 3",
        show_title="Example Anime",
        season=1,
        episode=3,
        progress=100,
    )
    trakt_client = MagicMock()
    trakt_client.is_authenticated.return_value = False
    anilist_client = MagicMock()
    anilist_client.is_authenticated.return_value = True
    anilist_client.update_progress = AsyncMock()
    mal_client = MagicMock()
    mal_client.is_authenticated.return_value = False
    mal_client.update_progress = AsyncMock()
    anime_match = {"is_anime": True, "anilist_id": 987, "mal_id": None, "episode_number": 3, "episodes": 12}

    with (
        patch.object(runtime.Config, "CO_WATCH_USER", "partner"),
        patch.object(runtime.user_mgr, "get_client", return_value=trakt_client),
        patch.object(
            runtime.user_mgr,
            "get_tracker_client",
            side_effect=lambda _u, tracker: anilist_client if tracker == "anilist" else mal_client,
        ),
        patch.object(runtime.anime_resolver, "resolve", new_callable=AsyncMock, return_value=anime_match),
        patch.object(runtime.queue_mgr, "enqueue"),
    ):
        status = await runtime.execute_cowatch_sync(parsed, "mark_watched", targets=["partner"])

    assert status == "partial"
    anilist_client.update_progress.assert_awaited_once_with(987, 3, 12)
    mal_client.update_progress.assert_not_awaited()
