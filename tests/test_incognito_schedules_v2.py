"""Deterministic tests for Incognito Mode V2 custom durations and recurring schedules."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from app.routes.incognito import IncognitoPauseRequest
from app.services.incognito_manager import IncognitoManager, evaluate_schedule_window
from app.services.incognito_store import IncognitoStore


class FakeClock:
    def __init__(self, dt: datetime) -> None:
        self.value = dt.timestamp()

    def __call__(self) -> float:
        return self.value

    def set(self, dt: datetime) -> None:
        self.value = dt.timestamp()


def _utc(year: int, month: int, day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=timezone.utc)


def test_same_day_schedule_boundaries_in_utc() -> None:
    sched = {
        "schedule_id": "s1",
        "scope": "global",
        "owner_username": "",
        "name": "Evening",
        "days_mask": 1 << 0,  # Monday
        "start_minute": 18 * 60,
        "end_minute": 22 * 60,
        "timezone": "UTC",
        "active": True,
    }
    # 2026-12-21 is Monday
    assert evaluate_schedule_window(sched, _utc(2026, 12, 21, 17, 59).timestamp()) is None
    active = evaluate_schedule_window(sched, _utc(2026, 12, 21, 18, 0).timestamp())
    assert active is not None and active.name == "Evening"
    assert evaluate_schedule_window(sched, _utc(2026, 12, 21, 21, 59).timestamp()) is not None
    assert evaluate_schedule_window(sched, _utc(2026, 12, 21, 22, 0).timestamp()) is None
    # Tuesday should not match Monday-only mask
    assert evaluate_schedule_window(sched, _utc(2026, 12, 22, 19, 0).timestamp()) is None


def test_overnight_schedule_crosses_midnight_using_start_day_mask() -> None:
    sched = {
        "schedule_id": "s_night",
        "scope": "global",
        "owner_username": "",
        "name": "Late Night",
        "days_mask": 1 << 4,  # Friday only
        "start_minute": 22 * 60,
        "end_minute": 2 * 60,
        "timezone": "UTC",
        "active": True,
    }
    # Friday 2026-12-25 22:30 -> active
    win = evaluate_schedule_window(sched, _utc(2026, 12, 25, 22, 30).timestamp())
    assert win is not None
    assert win.expires_at == _utc(2026, 12, 26, 2, 0).timestamp()
    # Saturday 2026-12-26 01:59 -> still active from Friday window
    assert evaluate_schedule_window(sched, _utc(2026, 12, 26, 1, 59).timestamp()) is not None
    # Saturday 2026-12-26 02:00 -> ended
    assert evaluate_schedule_window(sched, _utc(2026, 12, 26, 2, 0).timestamp()) is None
    # Saturday 2026-12-26 23:00 -> Saturday not in days_mask
    assert evaluate_schedule_window(sched, _utc(2026, 12, 26, 23, 0).timestamp()) is None


def test_dst_spring_forward_and_fall_back_transitions() -> None:
    la = ZoneInfo("America/Los_Angeles")
    # Spring forward: 2026-03-08 jumps from 01:59 PST (-08) to 03:00 PDT (-07)
    spring_sched = {
        "schedule_id": "s_spring",
        "scope": "global",
        "owner_username": "",
        "name": "Spring",
        "days_mask": 127,
        "start_minute": 2 * 60 + 30,  # nonexistent 02:30 local
        "end_minute": 4 * 60,
        "timezone": "America/Los_Angeles",
        "active": True,
    }
    before_jump = datetime(2026, 3, 8, 1, 59, tzinfo=la).timestamp()
    at_jump = datetime(2026, 3, 8, 3, 0, tzinfo=la).timestamp()
    assert evaluate_schedule_window(spring_sched, before_jump) is None
    spring_win = evaluate_schedule_window(spring_sched, at_jump)
    assert spring_win is not None
    assert spring_win.started_at == at_jump

    # Fall back: 2026-11-01 repeats 01:00–01:59 (PDT -07 then PST -08)
    fall_sched = {
        "schedule_id": "s_fall",
        "scope": "global",
        "owner_username": "",
        "name": "Fall",
        "days_mask": 127,
        "start_minute": 1 * 60 + 15,
        "end_minute": 1 * 60 + 45,
        "timezone": "America/Los_Angeles",
        "active": True,
    }
    first_occurrence = datetime(2026, 11, 1, 1, 30, tzinfo=la, fold=0).astimezone(timezone.utc).timestamp()
    second_occurrence = datetime(2026, 11, 1, 1, 30, tzinfo=la, fold=1).astimezone(timezone.utc).timestamp()
    after_second = datetime(2026, 11, 1, 1, 46, tzinfo=la, fold=1).astimezone(timezone.utc).timestamp()
    assert evaluate_schedule_window(fall_sched, first_occurrence) is not None
    assert evaluate_schedule_window(fall_sched, second_occurrence) is not None
    assert evaluate_schedule_window(fall_sched, after_second) is None


def test_manager_status_combines_manual_pause_schedules_and_rule_counts(tmp_path: Path) -> None:
    clock = FakeClock(_utc(2026, 12, 21, 20, 0))  # Monday 20:00 UTC
    store = IncognitoStore(tmp_path / "incognito.db")
    manager = IncognitoManager(store, clock=clock)

    sched = store.create_pause_schedule(
        "global", None, "Prime Quiet", 127, 19 * 60, 22 * 60, "UTC", active=True, now=clock()
    )
    store.create_exclusion_rule("global", None, "movie", {"tmdb": 100}, now=clock())
    store.create_exclusion_rule("personal", "alice", "series", {"tvdb": 200}, now=clock())

    status = manager.global_status()
    assert status.viewing_held is True
    assert status.global_active_source == "schedule"
    assert status.active_schedule is not None and status.active_schedule.schedule_id == sched["schedule_id"]
    assert status.active_rule_count == 1
    assert manager.next_pause_expiry() == _utc(2026, 12, 21, 22, 0).timestamp()

    # Manual pause takes precedence; resuming manual leaves schedule active
    manager.activate_pause("global", duration_seconds=1800)
    during_manual = manager.global_status()
    assert during_manual.global_active_source == "manual"
    assert manager.next_pause_expiry() == _utc(2026, 12, 21, 20, 30).timestamp()

    manager.resume_pause("global")
    after_resume = manager.global_status()
    assert after_resume.viewing_held is True
    assert after_resume.global_active_source == "schedule"

    # Personal schedule isolation & unattributed_hold
    store.delete_pause_schedule(sched["schedule_id"])
    store.create_pause_schedule("personal", "alice", "Alice Quiet", 127, 19 * 60, 22 * 60, "UTC", now=clock())
    g_status = manager.global_status()
    assert g_status.active_schedule is None
    assert g_status.unattributed_hold is True
    assert g_status.viewing_held is True

    alice = manager.personal_status("alice")
    assert alice.personal_active_source == "schedule"
    assert alice.personal_schedule is not None and alice.personal_schedule.name == "Alice Quiet"
    assert alice.active_rule_count == 1

    bob = manager.personal_status("bob")
    assert bob.personal_active_source is None
    assert bob.personal_schedule is None
    assert bob.active_rule_count == 0


@pytest.mark.parametrize("value", [5, 30, 45, 60, 1440, None])
def test_custom_pause_duration_valid(value: int | None) -> None:
    req = IncognitoPauseRequest(duration_minutes=value)
    assert req.duration_minutes == value


@pytest.mark.parametrize("value", [4, 0, -10, 1441, True])
def test_custom_pause_duration_invalid(value: int | bool) -> None:
    with pytest.raises(ValidationError):
        IncognitoPauseRequest(duration_minutes=value)


def test_corrupt_schedule_timezone_fails_closed(tmp_path: Path) -> None:
    clock = FakeClock(_utc(2026, 12, 21, 20, 0))
    store = IncognitoStore(tmp_path / "incognito.db")
    manager = IncognitoManager(store, clock=clock)
    sched = store.create_pause_schedule("global", None, "Night", 127, 19 * 60, 22 * 60, "UTC", now=clock())
    with store.transaction() as conn:
        conn.execute("UPDATE pause_schedules SET timezone='Invalid/Zone' WHERE schedule_id=?", (sched["schedule_id"],))

    status = manager.global_status()
    assert status.coverage == "unavailable"
    assert status.viewing_held is True
    assert manager.next_pause_expiry() is None


@pytest.mark.asyncio
async def test_status_endpoints_surface_active_schedule_and_rule_count(runtime, monkeypatch) -> None:
    from tests.helpers import make_async_test_client

    secret = "incognito-schedule-api-fixture"
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", secret)
    now = _utc(2026, 12, 21, 20, 0).timestamp()
    monkeypatch.setattr(runtime.incognito_mgr, "_clock", lambda: now)

    auth = runtime.dashboard_auth_mgr
    auth.create_account("alice", "synthetic-password")
    member = auth.authenticate("alice", "synthetic-password")
    assert member is not None

    store = runtime.incognito_mgr.store
    store.create_pause_schedule("global", None, "Global Quiet", 127, 19 * 60, 22 * 60, "UTC", now=now)
    store.create_pause_schedule("personal", "alice", "Alice Quiet", 127, 19 * 60, 22 * 60, "UTC", now=now)
    store.create_exclusion_rule("global", None, "movie", {"tmdb": 100}, now=now)
    store.create_exclusion_rule("personal", "alice", "series", {"tvdb": 200}, now=now)

    async with make_async_test_client(runtime.app) as client:
        g_resp = await client.get("/api/incognito/status", headers={"x-webhook-secret": secret})
        assert g_resp.status_code == 200
        g_data = g_resp.json()
        assert g_data["active"] is True
        assert g_data["active_source"] == "schedule"
        assert g_data["active_schedule_name"] == "Global Quiet"
        assert g_data["active_rule_count"] == 1
        assert g_data["indefinite"] is False

        client.cookies.set("dashboard_session", member.session_token)
        client.cookies.set("csrf_token", member.csrf_token)
        p_resp = await client.get("/api/incognito/personal/status")
        assert p_resp.status_code == 200
        p_data = p_resp.json()
        assert p_data["active"] is True
        assert p_data["global_active"] is True
        assert p_data["active_source"] == "schedule"
        assert p_data["active_schedule_name"] == "Alice Quiet"
        assert p_data["active_rule_count"] == 1
        assert p_data["indefinite"] is False
