from __future__ import annotations

import asyncio
import datetime
import json
from datetime import timezone
from unittest.mock import AsyncMock

import httpx
import pytest

from app.application import create_production_app
from app.config import Config
from app.services.crypto_manager import decrypt_bytes
from app.services.notifier import Notifier
from app.services.queue_manager import QueueManager
from app.services.settings_manager import SettingsManager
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


def test_queue_manager_stalled_counts_separates_failed_and_confirm_required(tmp_path):
    qm = QueueManager(db_path=tmp_path / "queue.db")
    # Pending items are ignored by get_stalled_counts
    qm.enqueue("sync_history", {"title": "Pending Show"}, status="pending")
    # Duplicate-sensitive failed rows count as confirm_required
    qm.enqueue("sync_history", {"title": "Uncertain Show"}, status="failed", error="HTTP 500")
    qm.enqueue("simkl_scrobble_stop", {"title": "Uncertain Film"}, status="failed", error="Timeout")
    # Non-duplicate-sensitive failed rows count as failed
    qm.enqueue("sync_ratings", {"title": "Rated Film"}, status="failed", error="HTTP 502")
    qm.enqueue("sync_collection", {"title": "Collected Film"}, status="failed", error="HTTP 503")

    assert qm.get_stalled_counts() == {"failed": 2, "confirm_required": 2, "total": 4}


def test_queue_manager_stalled_counts_excludes_privacy_held_items(tmp_path):
    now = [1_700_000_000.0]
    qm = QueueManager(db_path=tmp_path / "queue.db", clock=lambda: now[0])

    now[0] = 1_700_000_000.0 - 10_800  # 180 min ago
    qm.enqueue("sync_history", {"title": "Held Stale"}, status="pending", username="private_user")
    now[0] = 1_700_000_000.0 - 9_000  # 150 min ago
    qm.enqueue("sync_ratings", {"title": "Allowed Stale"}, status="pending", username="public_user")

    now[0] = 1_700_000_000.0 - 600
    qm.enqueue("sync_ratings", {"title": "Held Failed"}, status="failed", username="private_user", error="HTTP 502")
    qm.enqueue("sync_history", {"title": "Held Confirm"}, status="failed", username="private_user", error="Timeout")
    qm.enqueue(
        "scrobble_stop",
        {
            "movie": {"title": "Held Repair"},
            "__omniscrobble_eligibility_media": {"failure_class": "identity_repair_required"},
        },
        status="failed",
        username="private_user",
        error="HTTP 404",
    )
    qm.enqueue("sync_ratings", {"title": "Allowed Failed"}, status="failed", username="public_user", error="HTTP 503")
    qm.enqueue("sync_history", {"title": "Allowed Confirm"}, status="failed", username="public_user", error="Timeout")

    now[0] = 1_700_000_000.0
    # Without item_allowed, all rows are counted (preserves admin health summary).
    assert qm.get_stalled_counts(stale_pending_minutes=120) == {
        "failed": 2,
        "confirm_required": 2,
        "repair_required": 1,
        "total": 5,
        "stale_pending": 2,
        "oldest_pending_age_minutes": 180.0,
    }
    # With item_allowed, privacy-held failed, repair_required, confirm_required, and stale pending rows are excluded.
    assert qm.get_stalled_counts(
        stale_pending_minutes=120,
        item_allowed=lambda item: item["username"] == "public_user",
    ) == {
        "failed": 1,
        "confirm_required": 1,
        "total": 2,
        "stale_pending": 1,
        "oldest_pending_age_minutes": 150.0,
    }


@pytest.mark.asyncio
async def test_send_queue_stalled_alert_cooldown_toggle_fail_open_and_privacy():
    now = [1_700_000_000.0]
    notifier, calls = _make_notifier(now)

    # Zero items -> no alert
    assert await notifier.send_queue_stalled_alert(0, 0) is False
    assert calls == []

    # First stalled alert succeeds with aggregate counts only
    assert await notifier.send_queue_stalled_alert(2, 1) is True
    assert len(calls) == 1
    _, _, title, message = calls[0]
    assert "Offline queue attention needed" in title
    assert "3 queued delivery item(s)" in message
    assert "2 failed" in message
    assert "1 awaiting manual confirmation" in message
    assert "Queue Inspector" in message

    # Suppressed within 24h cooldown
    now[0] += 3600.0
    assert await notifier.send_queue_stalled_alert(5, 0) is False
    assert len(calls) == 1

    # Delivered again once 24h expires
    now[0] += 86_400.0
    assert await notifier.send_queue_stalled_alert(1, 0) is True
    assert len(calls) == 2

    # Failed delivery must not burn cooldown (fail open for retry)
    now[0] += 90_000.0
    notifier._deliver_operational_notification = AsyncMock(return_value=False)  # type: ignore[method-assign]
    assert await notifier.send_queue_stalled_alert(1, 0) is False
    notifier._deliver_operational_notification = AsyncMock(return_value=True)  # type: ignore[method-assign]
    assert await notifier.send_queue_stalled_alert(1, 0) is True

    # Toggle off suppresses delivery
    disabled_notifier, disabled_calls = _make_notifier([1_700_000_000.0], {"notify_on_queue_stalled": False})
    assert await disabled_notifier.send_queue_stalled_alert(3, 1) is False
    assert disabled_calls == []
    assert disabled_notifier.get_status()["notify_on_queue_stalled"] is False


@pytest.mark.asyncio
async def test_send_token_expiry_alert_respects_toggle(monkeypatch):
    now = [1_700_000_000.0]
    notifier, _ = _make_notifier(now, {"notify_on_token_expiry": False})
    notifier._deliver_token_expiry_alert = AsyncMock(return_value=True)  # type: ignore[method-assign]

    sent = await notifier.send_token_expiry_alert("Trakt", "Expiring soon", "https://example.invalid/auth")
    assert sent is False
    notifier._deliver_token_expiry_alert.assert_not_awaited()
    assert notifier.get_status()["notify_on_token_expiry"] is False

    enabled_notifier, _ = _make_notifier(now, {"notify_on_token_expiry": True})
    enabled_notifier._deliver_token_expiry_alert = AsyncMock(return_value=True)  # type: ignore[method-assign]
    assert await enabled_notifier.send_token_expiry_alert("Trakt", "Expiring soon", "https://example.invalid/auth")
    enabled_notifier._deliver_token_expiry_alert.assert_awaited_once()
    assert enabled_notifier.get_status()["notify_on_token_expiry"] is True


def test_backup_schedule_settings_defaults_clamping_validation_and_persistence(tmp_path):
    cfg = owned_config(tmp_path)
    cfg.BACKUP_SCHEDULE_ENABLED = False
    cfg.BACKUP_SCHEDULE_INTERVAL_HOURS = 24
    settings_file = tmp_path / "settings.json"
    mgr = SettingsManager(cfg, settings_file=settings_file, data_dir=tmp_path)

    assert mgr.get_backup_schedule_settings() == {"enabled": False, "interval_hours": 24}

    updated = mgr.update_backup_schedule_settings({"enabled": True, "interval_hours": 0})
    assert updated == {"enabled": True, "interval_hours": 1}

    updated = mgr.update_backup_schedule_settings({"interval_hours": 999})
    assert updated == {"enabled": True, "interval_hours": 168}

    with pytest.raises(ValueError, match="boolean"):
        mgr.update_backup_schedule_settings({"enabled": "yes"})
    with pytest.raises(ValueError, match="integer"):
        mgr.update_backup_schedule_settings({"interval_hours": True})
    with pytest.raises(ValueError, match="integer"):
        mgr.update_backup_schedule_settings({"interval_hours": 12.5})

    reloaded = SettingsManager(cfg, settings_file=settings_file, data_dir=tmp_path)
    assert reloaded.get_backup_schedule_settings() == {"enabled": True, "interval_hours": 168}
    assert reloaded.get_all_settings()["backup_schedule"] == {"enabled": True, "interval_hours": 168}


@pytest.mark.asyncio
async def test_settings_api_public_projection_omits_backup_schedule_and_admin_updates_wake_worker(tmp_path):
    cfg = owned_config(tmp_path)
    cfg.WEBHOOK_SECRET = "test-admin-secret"
    cfg.ALLOW_OPEN_ADMIN = False
    app = create_production_app(cfg, version="4.0.0")
    runtime = app.state.runtime
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            public_res = await client.get("/api/settings")
            assert public_res.status_code == 200
            public_data = public_res.json()
            assert "backup_schedule" not in public_data
            assert "backup_schedule" not in public_data["settings"]

            admin_headers = {"x-webhook-secret": "test-admin-secret"}
            admin_get = await client.get("/api/settings", headers=admin_headers)
            assert admin_get.status_code == 200
            assert admin_get.json()["backup_schedule"] == {"enabled": False, "interval_hours": 24}

            assert not runtime.backup_schedule_config_updated.is_set()
            update_res = await client.post(
                "/api/settings",
                headers=admin_headers,
                json={
                    "backup_schedule": {"enabled": True, "interval_hours": 12},
                    "notifications": {"notify_on_queue_stalled": False, "notify_on_token_expiry": False},
                },
            )
            assert update_res.status_code == 200
            assert update_res.json()["settings"]["backup_schedule"] == {"enabled": True, "interval_hours": 12}
            assert runtime.backup_schedule_config_updated.is_set()

            verify_notifs = runtime.settings_mgr.get_notifications(mask=True)
            assert verify_notifs["notify_on_queue_stalled"] is False
            assert verify_notifs["notify_on_token_expiry"] is False
    finally:
        await runtime.aclose()


@pytest.mark.asyncio
async def test_scheduled_backup_execution_retention_encryption_and_status(tmp_path):
    tick = [1_700_000_000.0]

    def fake_clock():
        tick[0] += 1.0
        return tick[0]

    cfg = owned_config(tmp_path)
    cfg.WEBHOOK_SECRET = "backup-admin-secret"
    cfg.BACKUP_RETENTION_COUNT = 2
    cfg.CONFIG_ENCRYPTION_KEY = "unit-test-encryption-key"
    cfg.BACKUP_SCHEDULE_ENABLED = True
    cfg.BACKUP_SCHEDULE_INTERVAL_HOURS = 6
    app = create_production_app(cfg, version="4.0.0", clock=fake_clock)
    runtime = app.state.runtime
    transport = httpx.ASGITransport(app=app)
    try:
        for _ in range(3):
            res = await runtime.run_scheduled_backup_once()
            assert "created" in res

        backup_dir = tmp_path / "data" / "backups"
        files = sorted(backup_dir.glob("omniscrobble-backup-*"))
        assert len(files) == 2
        assert all(p.name.endswith(".json") for p in files)
        # Encrypted backup wrapper has ciphertext envelope rather than plaintext zip
        envelope = json.loads(files[-1].read_text(encoding="utf-8"))
        assert envelope.get("encrypted") is True
        # Decryptability sanity check (decrypted bytes are the ZIP archive)
        decrypted = decrypt_bytes(envelope, cfg.CONFIG_ENCRYPTION_KEY)
        assert decrypted.startswith(b"PK")

        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            listed = await client.get("/api/backup/snapshots", headers={"x-webhook-secret": "backup-admin-secret"})
            assert listed.status_code == 200
            data = listed.json()
            assert data["retention_count"] == 2
            assert len(data["snapshots"]) == 2
            assert data["schedule"]["enabled"] is True
            assert data["schedule"]["interval_hours"] == 6
            assert data["schedule"]["encrypted_by_default"] is True
            assert data["schedule"]["last_status"] == "ok"
            assert data["schedule"]["last_created"] == files[-1].name
            assert data["schedule"]["last_error"] is None
            assert data["schedule"]["last_run_at"] is not None

            demo_listed = await client.get(
                "/api/backup/snapshots?demo=true",
                headers={"x-webhook-secret": "backup-admin-secret"},
            )
            assert demo_listed.status_code == 200
            demo_data = demo_listed.json()
            assert demo_data["snapshots"] == []
            assert demo_data["schedule"]["enabled"] is False
            assert demo_data["schedule"]["last_created"] is None
    finally:
        await runtime.aclose()


@pytest.mark.asyncio
async def test_scheduled_backup_failure_sanitizes_error_and_sends_throttled_alert(tmp_path, monkeypatch):
    now = [1_700_000_000.0]
    cfg = owned_config(tmp_path)
    cfg.WEBHOOK_SECRET = "super-secret-token-value"
    app = create_production_app(cfg, version="4.0.0", clock=lambda: now[0])
    runtime = app.state.runtime
    delivered_alerts: list[tuple[str, str]] = []

    async def fake_deliver(destinations, severity, title, message, client=None):
        delivered_alerts.append((title, message))
        return True

    runtime.notifier._deliver_operational_notification = AsyncMock(side_effect=fake_deliver)  # type: ignore[method-assign]

    class FailingBackupMgr:
        def create_snapshot(self):
            raise OSError("Disk full while writing ?token=super-secret-token-value")

    monkeypatch.setattr(runtime, "_backup_manager", lambda: FailingBackupMgr())
    try:
        res1 = await runtime.run_scheduled_backup_once()
        assert res1["status"] == "failed"
        assert "super-secret-token-value" not in res1["error"]
        status = runtime.get_backup_schedule_status()
        assert status["last_status"] == "failed"
        assert "super-secret-token-value" not in (status["last_error"] or "")
        assert len(delivered_alerts) == 1
        assert "Scheduled backup failed" in delivered_alerts[0][0]
        assert "super-secret-token-value" not in delivered_alerts[0][1]

        # Throttled within 24h
        now[0] += 3600.0
        await runtime.run_scheduled_backup_once()
        assert len(delivered_alerts) == 1

        # Sent again after 24h
        now[0] += 86_400.0
        await runtime.run_scheduled_backup_once()
        assert len(delivered_alerts) == 2
    finally:
        await runtime.aclose()


@pytest.mark.asyncio
async def test_backup_schedule_worker_loop_waits_when_disabled_and_runs_when_enabled(tmp_path, monkeypatch):
    cfg = owned_config(tmp_path)
    cfg.BACKUP_SCHEDULE_ENABLED = False
    cfg.BACKUP_SCHEDULE_INTERVAL_HOURS = 1
    now = [1_700_000_000.0]
    wake_count = 0

    async def fast_sleep(seconds: float) -> None:
        nonlocal wake_count
        wake_count += 1
        now[0] += seconds
        await asyncio.sleep(0)

    app = create_production_app(cfg, version="4.0.0", clock=lambda: now[0], sleep=fast_sleep)
    runtime = app.state.runtime
    ran = asyncio.Event()
    calls = 0

    async def fake_backup_once():
        nonlocal calls
        calls += 1
        ran.set()
        return {"created": "omniscrobble-backup-test.zip"}

    monkeypatch.setattr(runtime, "run_scheduled_backup_once", fake_backup_once)
    task = asyncio.create_task(runtime.backup_schedule_worker_loop())
    try:
        await asyncio.sleep(0.02)
        assert calls == 0
        assert runtime.backup_schedule_state["next_run_at"] is None

        runtime.settings_mgr.update_backup_schedule_settings({"enabled": True, "interval_hours": 1})
        runtime.backup_schedule_config_updated.set()
        await asyncio.wait_for(ran.wait(), timeout=2.0)
        assert calls >= 1
        assert isinstance(runtime.backup_schedule_state["next_run_at"], str)
        assert datetime.datetime.fromisoformat(runtime.backup_schedule_state["next_run_at"]).tzinfo == timezone.utc
    finally:
        task.cancel()
        await task
        await runtime.aclose()


@pytest.mark.asyncio
async def test_queue_worker_loop_triggers_stalled_alert_for_failed_items(tmp_path, monkeypatch):
    cfg = owned_config(tmp_path)
    triggered = asyncio.Event()
    observed: list[tuple[int, int]] = []

    async def fast_sleep(_seconds: float) -> None:
        await asyncio.sleep(0)

    app = create_production_app(cfg, version="4.0.0", sleep=fast_sleep)
    runtime = app.state.runtime
    from app.plex_parser import ParsedMedia

    allowed_media = ParsedMedia(
        event="media.scrobble",
        username="alice",
        media_type="movie",
        title="Allowed Movie",
        server_type="plex",
        duration_ms=5_400_000,
        ids={"tmdb": 12345},
    )
    runtime.queue_mgr.enqueue("sync_ratings", {"title": "Secret Movie"}, status="failed", error="HTTP 502")
    runtime.queue_mgr.enqueue(
        "sync_history",
        {"movie": {"title": "Allowed Movie", "ids": {"tmdb": 12345}}},
        status="failed",
        error="Timeout",
        eligibility_media=allowed_media,
    )
    # Privacy-held (missing eligibility metadata) must be excluded from stalled alert counts.
    runtime.queue_mgr.enqueue("sync_history", {"title": "Held Show"}, status="failed", error="Timeout")

    async def fake_alert(failed_count: int, confirm_required_count: int = 0) -> bool:
        observed.append((failed_count, confirm_required_count))
        triggered.set()
        return True

    monkeypatch.setattr(runtime.notifier, "send_queue_stalled_alert", fake_alert)
    task = asyncio.create_task(runtime.queue_worker_loop())
    try:
        await asyncio.wait_for(triggered.wait(), timeout=2.0)
        assert observed[0] == (1, 1)
    finally:
        task.cancel()
        await task
        await runtime.aclose()


@pytest.mark.asyncio
async def test_setup_checklist_html_keeps_three_items_and_adds_dismiss_restore_controls(tmp_path):
    cfg = owned_config(tmp_path)
    cfg.ALLOW_OPEN_ADMIN = True
    app = create_production_app(cfg, version="4.0.0")
    runtime = app.state.runtime
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            res = await client.get("/")
        assert res.status_code == 200
        html_doc = res.text
        assert 'id="setup-checklist-dismiss-btn"' in html_doc
        assert 'id="setup-checklist-restore"' in html_doc
        assert "Listen Mode" in html_doc
        # Verify exactly 3 <li> items inside #setup-checklist
        start = html_doc.index('id="setup-checklist"')
        end = html_doc.index("</ol>", start)
        checklist_fragment = html_doc[start:end]
        assert checklist_fragment.count("<li ") == 3
    finally:
        await runtime.aclose()


@pytest.mark.asyncio
async def test_operational_discord_notification_sets_omniscrobble_username():
    captured_payloads: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_payloads.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(204)

    class FakeSettings:
        def get_custom_notifications(self):
            return {"discord_webhook_url": "https://discord.example.invalid/api/webhooks/123/abc"}

    notifier = Notifier(Config, settings=FakeSettings())
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        delivered = await notifier._deliver_operational_notification(
            {"discord"},
            "high",
            "Offline queue attention needed",
            "1 queued delivery item(s) need review.",
            client=client,
        )

    assert delivered is True
    assert len(captured_payloads) == 1
    assert captured_payloads[0]["username"] == "Omniscrobble"
    assert captured_payloads[0]["embeds"][0]["title"] == "Offline queue attention needed"
