"""Clock ownership must control expiry, persistence and outgoing tracker state."""

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from unittest.mock import AsyncMock

import httpx
import pytest
import pytest_asyncio

from app.application import create_production_app
from app.clients.trakt_client import _retry_delay
from app.plex_parser import ParsedMedia
from app.services.dashboard_auth_manager import DashboardAuthManager
from tests.test_composition import owned_config


@dataclass
class FakeClock:
    value: float = datetime(2031, 6, 2, 20, tzinfo=timezone.utc).timestamp()

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += seconds

    def utc(self):
        return datetime.fromtimestamp(self.value, timezone.utc)


@pytest_asyncio.fixture
async def clocked_runtime(tmp_path):
    clock = FakeClock()
    config = owned_config(tmp_path)
    config.WEBHOOK_SECRET = "clock-fixture-secret"
    config.BACKGROUND_CLOUD_SYNC_INTERVAL_HOURS = 2
    config.AUTO_ADD_FROM_WATCHLIST = False
    owner = create_production_app(config, version="3.5.0", clock=clock).state.runtime
    try:
        yield owner, clock
    finally:
        await owner.aclose()


@pytest.mark.asyncio
async def test_account_http_session_expires_exactly_at_owned_deadline(clocked_runtime):
    runtime, clock = clocked_runtime
    runtime.dashboard_auth_mgr.create_account("casey", "clock test password")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=runtime.app), base_url="http://testserver"
    ) as client:
        assert (
            await client.post("/api/account/login", json={"username": "casey", "password": "clock test password"})
        ).status_code == 200
        assert (await client.get("/api/account/me")).json()["username"] == "casey"
        clock.advance(runtime.dashboard_auth_mgr.session_lifetime_seconds - 1)
        assert (await client.get("/api/account/me")).status_code == 200
        clock.advance(1)
        assert (await client.get("/api/account/me")).status_code == 401


def test_login_throttle_and_audit_follow_injected_time(tmp_path):
    clock = FakeClock()
    manager = DashboardAuthManager(tmp_path / "accounts.json", clock=clock)
    manager.create_account("casey", "clock test password")
    for _ in range(10):
        assert manager.authenticate("missing", "bad password", "same-client") is None
    assert manager.authenticate("casey", "clock test password", "same-client") is None
    clock.advance(59)
    assert manager.authenticate("casey", "clock test password", "same-client") is None
    clock.advance(1)
    session = manager.authenticate("casey", "clock test password", "same-client")
    assert session is not None
    assert manager.session_has_csrf(session.session_token, session.csrf_token)
    audit = json.loads(manager.audit_file.read_text())
    assert audit[-1]["timestamp"] == int(clock())


@pytest.mark.asyncio
async def test_queue_lease_boundary_quarantines_history_and_reclaims_safe_work(clocked_runtime):
    runtime, clock = clocked_runtime
    queue = runtime.queue_mgr
    history = queue.enqueue("sync_history", {"movies": []})
    safe = queue.enqueue("sync_ratings", {"movies": []})
    assert {item["id"] for item in queue.claim_pending(lease_seconds=300)} == {history, safe}
    clock.advance(299)
    assert queue.claim_pending(lease_seconds=300) == []
    clock.advance(1)
    assert [item["id"] for item in queue.claim_pending(lease_seconds=300)] == [safe]
    assert queue.get_all_count()["failed"] == 1
    queue.mark_success(safe)
    clock.advance(86400)
    assert queue.prune_queue(days=1) == 1  # Older uncertain history only.
    assert queue.get_all_count()["completed"] == 1
    clock.advance(1)
    assert queue.prune_queue(days=1) == 1


@pytest.mark.asyncio
async def test_owned_clock_dates_watch_lists_activity_debugger_and_demo(clocked_runtime):
    runtime, clock = clocked_runtime
    watch_list = runtime.watch_list_mgr.create_list("Clock picks")
    assert watch_list["created_at"] == clock.utc().isoformat()
    clock.advance(10)
    runtime.watch_list_mgr.add_item(watch_list["id"], {"title": "Clock Film", "media_type": "movie"})
    stored = runtime.watch_list_mgr.get_all()["lists"][0]
    assert stored["updated_at"] == stored["items"][0]["added_at"] == clock.utc().isoformat()
    media = ParsedMedia(event="media.scrobble", media_type="movie", title="Clock Film", username="casey")
    runtime.log_event(media, "scrobble", {"synced_trackers": ["trakt"]})
    details = runtime.recent_events[0]["tracker_delivery_details"]["trakt"]
    assert details["updated_at"] == clock.utc().isoformat()
    runtime.webhook_debugger.record_auth_rejection("plex", "/webhook")
    entry = runtime.webhook_debugger.record("plex", "/webhook", {})
    assert entry["timestamp"] == clock.utc().isoformat()
    assert runtime.webhook_debugger.get_auth_rejection_summary(60)["count"] == 1
    clock.advance(60)
    assert runtime.webhook_debugger.get_auth_rejection_summary(60)["count"] == 1
    clock.advance(0.1)
    assert runtime.webhook_debugger.get_auth_rejection_summary(60)["count"] == 0
    demo = runtime.demo_mgr.get_demo_background_sync_status()
    expected = datetime.fromtimestamp(clock()) + timedelta(hours=22)
    assert demo["next_scheduled_run"] == expected.isoformat()


@pytest.mark.asyncio
async def test_sync_telemetry_and_schedule_share_owner_clock(clocked_runtime, monkeypatch):
    runtime, clock = clocked_runtime
    server = runtime.reverse_sync_mgr.plex
    monkeypatch.setattr(server, "is_configured", lambda: True)
    monkeypatch.setattr(server, "check_connection", AsyncMock(return_value={"status": "connected"}))
    monkeypatch.setattr(server, "get_library_sections", AsyncMock(return_value=[]))
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.trakt, "get_watched_movies", AsyncMock(return_value=[]))
    monkeypatch.setattr(runtime.trakt, "get_watched_shows", AsyncMock(return_value=[]))
    monkeypatch.setattr(runtime.trakt, "get_ratings", AsyncMock(return_value=[]))
    monkeypatch.setattr(runtime.simkl, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.simkl, "get_all_items", AsyncMock(side_effect=lambda kind: {kind: []}))
    await runtime.reverse_sync_mgr.scan_discrepancies()
    await runtime.cross_tracker_sync.scan_discrepancies()
    assert (await runtime.reverse_sync_mgr.get_status())["last_scan_time"] == clock()
    assert (await runtime.cross_tracker_sync.get_status())["last_scan_time"] == clock()
    csv = runtime.letterboxd.generate_csv()

    def export():
        clock.advance(8)
        return csv

    monkeypatch.setattr(runtime.letterboxd, "generate_csv", export)
    result = await runtime.cloud_sync_mgr.run_sync_cycle(
        letterboxd_client=runtime.letterboxd,
        reverse_sync_mgr=runtime.reverse_sync_mgr,
        cross_tracker_sync=runtime.cross_tracker_sync,
        arr_bridge=runtime.arr_bridge,
    )
    assert result["duration_seconds"] == 8
    assert result["last_run_timestamp"] == clock.utc().isoformat()
    assert result["next_scheduled_run"] == (clock.utc() + timedelta(hours=2)).isoformat()
    assert json.loads(runtime.cloud_sync_mgr.state_file.read_text())["last_run_timestamp"] == clock.utc().isoformat()


@pytest.mark.asyncio
async def test_analytics_digest_and_automation_windows_advance_without_waiting(clocked_runtime):
    runtime, clock = clocked_runtime
    timestamp = datetime.fromtimestamp(clock()).strftime("%Y-%m-%d %H:%M:%S")
    runtime.EVENTS_FILE.write_text(
        json.dumps([{"timestamp": timestamp, "action": "scrobble", "media_type": "movie", "title": "Clock Film"}])
    )
    assert runtime.analytics_mgr.get_summary(period="week")["total_scrobbles"] == 1
    assert runtime.digest_mgr.generate_digest_stats(days=7)["total_scrobbles"] == 1
    runtime.automation_rules_mgr.replace_rules(
        [
            {
                "name": "Monday evening",
                "enabled": True,
                "priority": 1,
                "action": "suppress",
                "conditions": {"time_window": {"start": "20:00", "end": "21:00", "days": ["mon"], "timezone": "UTC"}},
            }
        ]
    )
    assert runtime.automation_rules_mgr.evaluate({})["decision"] == "suppress"
    clock.advance(3601)
    assert runtime.automation_rules_mgr.evaluate({})["decision"] == "allow"
    clock.advance(7 * 86400)
    assert runtime.analytics_mgr.get_summary(period="week")["total_scrobbles"] == 0
    assert runtime.digest_mgr.generate_digest_stats(days=7)["total_scrobbles"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name,method,cache", [("sonarr", "get_series", "_cached_series"), ("radarr", "get_movies", "_cached_movies")]
)
async def test_acquisition_client_cache_expires_at_owned_boundary(clocked_runtime, monkeypatch, name, method, cache):
    runtime, clock = clocked_runtime
    client = getattr(runtime, name)
    client.base_url = "https://acquisition.invalid"
    client.api_key = "clock-test-key"
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(200, json=[{"id": len(calls), "title": "Clock Film"}])

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as transport:
        first = await getattr(client, method)(client=transport)
        clock.advance(client._cache_ttl - 1)
        assert await getattr(client, method)(client=transport) == first
        assert len(calls) == 1
        clock.advance(1)
        assert (await getattr(client, method)(client=transport))[0]["id"] == 2
        assert len(calls) == 2


@pytest.mark.asyncio
async def test_partner_token_health_and_retry_after_use_owner_clock(clocked_runtime, monkeypatch):
    runtime, clock = clocked_runtime
    partner = runtime.user_mgr.get_client("partner")
    partner.save_tokens({"access_token": "clock-test-access", "created_at": int(clock()), "expires_in": 86401})
    assert partner.get_token_info()["days_remaining"] == 1
    refresh = AsyncMock(return_value={"access_token": "refreshed"})
    monkeypatch.setattr(partner, "refresh_token", refresh)
    clock.advance(2)
    health = await runtime.token_health_mgr.evaluate_trakt(partner)
    assert health["needs_reauth"] is False
    refresh.assert_awaited_once()
    header = format_datetime(clock.utc() + timedelta(seconds=17), usegmt=True)
    assert _retry_delay(header, 0, clock=clock) == 17
    clock.advance(18)
    assert _retry_delay(header, 0, clock=clock) == 0


@pytest.mark.asyncio
async def test_playback_position_estimates_use_owned_time_until_an_explicit_stop(clocked_runtime):
    runtime, clock = clocked_runtime
    media = ParsedMedia(
        event="media.play",
        media_type="movie",
        title="Clock Film",
        username="casey",
        duration_ms=100_000,
        view_offset_ms=0,
    )
    runtime.playback_mgr.update_playback(media)
    clock.advance(25)
    assert runtime.playback_mgr.get_active_sessions()[0]["progress"] == 25
    runtime.playback_mgr.stop_playback(media.model_copy(update={"event": "media.stop"}))
    assert runtime.playback_mgr.recently_finished["progress"] == 0
    assert runtime.playback_mgr.recently_finished["finished_at"] == clock()
