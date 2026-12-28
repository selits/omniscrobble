from __future__ import annotations

import asyncio
import datetime
import logging
from unittest.mock import AsyncMock

import httpx
import pytest

from app.application import create_production_app
from app.config import Config, parse_daily_time, resolve_log_level, resolve_timezone_name
from app.services.notifier import Notifier
from app.services.queue_manager import QueueManager
from tests.test_composition import owned_config


def _make_notifier(clock_ref: list[float], overrides: dict | None = None) -> tuple[Notifier, list[tuple]]:
    calls: list[tuple] = []

    class FakeSettings:
        def get_custom_notifications(self):
            return dict(overrides or {})

    notifier = Notifier(
        Config,
        settings=FakeSettings(),
        clock=lambda: clock_ref[0],
    )

    async def fake_deliver(destinations, severity, title, message, client=None):
        calls.append((set(destinations), severity, title, message))
        return True

    notifier._deliver_operational_notification = AsyncMock(side_effect=fake_deliver)  # type: ignore[method-assign]
    return notifier, calls


def test_config_helpers_and_env_resolution(monkeypatch):
    assert resolve_log_level(None) == ("INFO", logging.INFO)
    assert resolve_log_level("warning") == ("WARNING", logging.WARNING)
    assert resolve_log_level("  debug ") == ("DEBUG", logging.DEBUG)
    assert resolve_log_level("INVALID") == ("INFO", logging.INFO)

    assert parse_daily_time("") is None
    assert parse_daily_time("25:00") is None
    assert parse_daily_time("02:60") is None
    assert parse_daily_time("02:30") == (2, 30)
    assert parse_daily_time("00:05") == (0, 5)

    assert resolve_timezone_name("") == "UTC"
    assert resolve_timezone_name("America/Los_Angeles") == "America/Los_Angeles"
    assert resolve_timezone_name("Not/A_Zone") == "UTC"

    monkeypatch.setenv("LOG_LEVEL", "warning")
    monkeypatch.setenv("QUEUE_STALLED_PENDING_MINUTES", "90")
    monkeypatch.setenv("QUEUE_SAFETY_CHECK_TIME", "2:30")
    monkeypatch.setenv("QUEUE_SAFETY_CHECK_TIMEZONE", "America/Los_Angeles")
    try:
        Config._read_environment()
        assert Config.LOG_LEVEL == "WARNING"
        assert Config.QUEUE_STALLED_PENDING_MINUTES == 90
        assert Config.QUEUE_SAFETY_CHECK_TIME == "02:30"
        assert Config.QUEUE_SAFETY_CHECK_TIMEZONE == "America/Los_Angeles"
    finally:
        monkeypatch.delenv("LOG_LEVEL", raising=False)
        monkeypatch.delenv("QUEUE_STALLED_PENDING_MINUTES", raising=False)
        monkeypatch.delenv("QUEUE_SAFETY_CHECK_TIME", raising=False)
        monkeypatch.delenv("QUEUE_SAFETY_CHECK_TIMEZONE", raising=False)
        Config._read_environment()


def test_queue_manager_stalled_counts_and_stale_pending(tmp_path):
    now = [1_700_000_000.0]
    qm = QueueManager(db_path=tmp_path / "queue.db", clock=lambda: now[0])

    # Fresh pending item (30 min old)
    now[0] = 1_700_000_000.0 - 1800
    qm.enqueue("sync_ratings", {"title": "Fresh"}, status="pending")
    # Stale pending item (150 min old)
    now[0] = 1_700_000_000.0 - 9000
    qm.enqueue("sync_collection", {"title": "Stale"}, status="pending")
    # Failed items (under 2h)
    now[0] = 1_700_000_000.0 - 300
    qm.enqueue("sync_ratings", {"title": "Failed Rating"}, status="failed", error="HTTP 502")
    qm.enqueue("sync_history", {"title": "Uncertain Watch"}, status="failed", error="Timeout")

    now[0] = 1_700_000_000.0
    # Default call preserves backwards-compatible 3-key shape
    assert qm.get_stalled_counts() == {"failed": 1, "confirm_required": 1, "total": 2}
    assert qm.get_stalled_counts(stale_pending_minutes=120) == {
        "failed": 1,
        "confirm_required": 1,
        "total": 2,
        "stale_pending": 1,
        "oldest_pending_age_minutes": 150.0,
    }


def test_queue_manager_health_summary_redacts_and_masks(tmp_path):
    now = [1_700_000_000.0]
    qm = QueueManager(db_path=tmp_path / "queue.db", clock=lambda: now[0])

    now[0] = 1_700_000_000.0 - 7800  # 130 min ago
    qm.enqueue("sync_ratings", {"title": "Pending Title"}, status="pending", username="alice")
    now[0] = 1_700_000_000.0 - 600
    qm.enqueue("sync_ratings", {"title": "Rate Secret"}, status="failed", username="alice", error="HTTP 429 rate limit")
    qm.enqueue("sync_history", {"title": "Hidden Show"}, status="failed", username="bob", error="Timeout")

    now[0] = 1_700_000_000.0
    summary = qm.get_health_summary(
        stale_pending_minutes=120,
        item_allowed=lambda item: item["event_type"] == "sync_ratings",
    )
    assert summary["status"] == "supported"
    assert summary["pending"] == 1
    assert summary["pending_count"] == 1
    assert summary["failed_count"] == 2
    assert summary["stale_pending_count"] == 1
    assert summary["oldest_pending_age_minutes"] == 130.0
    assert len(summary["failed_items"]) == 2

    allowed_item = summary["failed_items"][0]
    held_item = summary["failed_items"][1]
    assert allowed_item["status"] == "failed"
    assert allowed_item["username"] != "alice"
    assert allowed_item["last_error"] == "The tracker limited the request rate."
    assert held_item == {"id": held_item["id"], "label": "Held by privacy policy", "status": "held"}


@pytest.mark.asyncio
async def test_health_details_endpoint_auth_and_queue_block(tmp_path):
    cfg = owned_config(tmp_path)
    cfg.WEBHOOK_SECRET = "test-admin-secret"
    cfg.QUEUE_STALLED_PENDING_MINUTES = 120
    now = [1_700_000_000.0]
    app = create_production_app(cfg, version="4.4.3", clock=lambda: now[0])
    runtime = app.state.runtime
    now[0] = 1_700_000_000.0 - 9000
    runtime.queue_mgr.enqueue("sync_ratings", {"title": "Stale Secret"}, status="pending")
    now[0] = 1_700_000_000.0 - 120
    runtime.queue_mgr.enqueue("sync_ratings", {"title": "Failed Secret"}, status="failed", error="HTTP 502")
    now[0] = 1_700_000_000.0

    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            unauth = await client.get("/api/health/details")
            assert unauth.status_code == 401

            resp = await client.get("/api/health/details", headers={"x-webhook-secret": "test-admin-secret"})
            assert resp.status_code == 200
            queue = resp.json()["queue"]
            assert queue["status"] == "supported"
            assert queue["pending"] == 1
            assert queue["pending_count"] == 1
            assert queue["failed_count"] == 1
            assert queue["stale_pending_count"] == 1
            assert queue["oldest_pending_age_minutes"] == 150.0
            assert len(queue["failed_items"]) == 1
            assert "Failed Secret" not in str(queue)
    finally:
        await runtime.aclose()


@pytest.mark.asyncio
async def test_notifier_stale_pending_and_bypass_cooldown():
    now = [1_700_000_000.0]
    notifier, calls = _make_notifier(now)

    assert (
        await notifier.send_queue_stalled_alert(0, 0, stale_pending_count=2, oldest_pending_age_minutes=145.0) is True
    )
    assert len(calls) == 1
    assert "pending over threshold (oldest 145m)" in calls[0][3]

    # Regular repeat within cooldown is suppressed
    now[0] += 60
    assert (
        await notifier.send_queue_stalled_alert(0, 0, stale_pending_count=2, oldest_pending_age_minutes=146.0) is False
    )
    assert len(calls) == 1

    # Scheduled safety check bypasses cooldown
    assert (
        await notifier.send_queue_stalled_alert(
            0, 0, stale_pending_count=2, oldest_pending_age_minutes=146.0, bypass_cooldown=True
        )
        is True
    )
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_queue_worker_loop_triggers_scheduled_safety_check_in_timezone(tmp_path, monkeypatch):
    cfg = owned_config(tmp_path)
    cfg.QUEUE_STALLED_PENDING_MINUTES = 120
    cfg.QUEUE_SAFETY_CHECK_TIME = "02:30"
    cfg.QUEUE_SAFETY_CHECK_TIMEZONE = "America/Los_Angeles"
    # 2026-12-28 02:35 PST == 2026-12-28 10:35 UTC
    check_ts = datetime.datetime(2026, 12, 28, 10, 35, tzinfo=datetime.timezone.utc).timestamp()
    now = [check_ts]
    triggered = asyncio.Event()
    observed: list[dict] = []

    async def fast_sleep(_seconds: float) -> None:
        await asyncio.sleep(0)

    app = create_production_app(cfg, version="4.4.3", clock=lambda: now[0], sleep=fast_sleep)
    runtime = app.state.runtime
    now[0] = check_ts - 9000  # 150 min stale
    runtime.queue_mgr.enqueue("sync_collection", {"title": "Stale Collection"}, status="pending")
    now[0] = check_ts

    async def fake_alert(
        failed_count: int,
        confirm_required_count: int = 0,
        client=None,
        *,
        stale_pending_count: int = 0,
        oldest_pending_age_minutes: float | None = None,
        bypass_cooldown: bool = False,
    ) -> bool:
        observed.append(
            {
                "failed": failed_count,
                "confirm_required": confirm_required_count,
                "stale_pending": stale_pending_count,
                "oldest": oldest_pending_age_minutes,
                "bypass_cooldown": bypass_cooldown,
            }
        )
        triggered.set()
        return True

    async def noop_process_queue(*_args, **_kwargs):
        return {"processed": 0, "succeeded": 0, "failed": 0}

    monkeypatch.setattr(runtime, "process_queue", noop_process_queue)
    monkeypatch.setattr(runtime.notifier, "send_queue_stalled_alert", fake_alert)
    task = asyncio.create_task(runtime.queue_worker_loop())
    try:
        await asyncio.wait_for(triggered.wait(), timeout=2.0)
        assert observed[0]["stale_pending"] == 1
        assert observed[0]["oldest"] == 150.0
        assert observed[0]["bypass_cooldown"] is True
    finally:
        task.cancel()
        await task
        await runtime.aclose()
