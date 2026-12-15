"""Focused tests migrated from the former test_scrobbler monolith."""

import io
import json
import logging
import zipfile
from datetime import datetime, timezone
from unittest.mock import AsyncMock, Mock, patch

import httpx
import pytest

from app.services.incognito_manager import PlaybackSessionIdentity
from app.services.retained_activity import ACTIVITY_SESSION_KEY
from tests.helpers import (
    _ensure_servers_enabled_for_tests,  # noqa: F401
    make_async_test_client,
)

pytestmark = pytest.mark.usefixtures("_ensure_servers_enabled_for_tests")


@pytest.mark.asyncio
async def test_skipped_session_is_removed_from_inspector_and_review_access(runtime, monkeypatch):
    secret = "fixture-inspector-privacy"
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", secret)
    monkeypatch.setattr(runtime.Config, "PLEX_ALLOWED_USERS", [])
    runtime.settings_mgr.set_server_enabled("jellyfin", True)

    async def process(media, **_kwargs):
        runtime.playback_mgr.update_playback(media)
        event_id = runtime.log_event(
            media,
            "pending_review",
            {"status": "pending_review"},
            review_payload={"event": media.event, "title": media.title},
        )
        return {"status": "pending_review", "event_id": event_id}

    process_mock = AsyncMock(side_effect=process)
    monkeypatch.setattr(runtime, "process_media_event", process_mock)

    def payload(session, item, title):
        return {
            "NotificationType": "PlaybackStart",
            "ServerId": "fixture-server",
            "UserId": "fixture-account",
            "User": {"Name": "viewer"},
            "PlaySessionId": session,
            "Item": {"Id": item, "Type": "Movie", "Name": title},
            "test_note": title,
        }

    retained = payload("retained-session", "retained-item", "Independent viewing fixture")
    protected = payload("private-session", "private-item", "Protected viewing fixture")
    headers = {"x-webhook-secret": secret}
    async with make_async_test_client(runtime.app) as client:
        await client.post("/webhook/jellyfin", json=retained, headers=headers)
        posted = await client.post("/webhook/jellyfin", json=protected, headers=headers)
        assert posted.json()["status"] == "pending_review"
        event_id = posted.json()["event_id"]
        before = await client.get("/api/debug/webhooks?limit=1", headers=headers)
        first = before.json()["webhooks"][0]
        assert first["payload"]["test_note"] == "Protected viewing fixture"
        assert ACTIVITY_SESSION_KEY not in before.text
        pending = await client.get("/api/automation/review", headers=headers)
        assert pending.json()["total"] == 2

        sessions = await client.get("/api/incognito/sessions", headers=headers)
        session = next(entry for entry in sessions.json()["sessions"] if "Protected viewing fixture" in entry["title"])
        skipped = await client.post(
            "/api/incognito/skip-session", json={"session_id": session["session_id"]}, headers=headers
        )
        assert skipped.json()["status"] == "private"

        after = await client.get("/api/debug/webhooks?limit=1", headers=headers)
        assert [row["payload"]["test_note"] for row in after.json()["webhooks"]] == ["Independent viewing fixture"]
        assert runtime.webhook_debugger.get_payload(first["id"]) is None
        pending = await client.get("/api/automation/review", headers=headers)
        assert pending.json()["total"] == 1
        assert "Protected viewing fixture" not in pending.text

        process_mock.reset_mock()
        for decision in ("approve", "reject"):
            response = await client.post(
                f"/api/automation/review/{event_id}", json={"decision": decision}, headers=headers
            )
            assert response.status_code == 404
        for dispatch in (False, True):
            replay = await client.post(
                "/api/debug/replay",
                json={"source": "jellyfin", "payload": first["payload"], "dispatch": dispatch},
                headers=headers,
            )
            assert replay.json() == {"status": "filtered", "message": "Observation excluded by policy."}
        process_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_incognito_withholds_log_windows_from_buffer_and_backup(runtime, monkeypatch):
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "log-viewer-fixture")
    monkeypatch.setattr(runtime.Config, "CONFIG_ENCRYPTION_KEY", "")
    manager = runtime.incognito_mgr
    start = float(int(manager._clock()))
    now = start
    monkeypatch.setattr(manager, "_clock", lambda: now)
    session = PlaybackSessionIdentity("jellyfin", "server-a", "account-a", "session-fixture")
    decision = manager.decide_viewing(session, owner_id=None, started_at=start - 30)
    now += 5
    assert manager.skip_session(decision.decision_id)
    now += 5
    manager.activate_pause("global")
    now += 10
    assert manager.resume_pause("global")

    def stamp(timestamp):
        return datetime.fromtimestamp(timestamp, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    messages = [
        (start - 31, "Earlier service record"),
        (start - 29, "Skipped playback title"),
        (start + 6, "Service record between protections"),
        (start + 10, "Viewing during pause"),
        (start + 20, "Service record after resume"),
    ]
    for timestamp, message in messages:
        record = logging.LogRecord("sync", logging.INFO, "", 0, message, (), None)
        record.created = timestamp
        runtime.log_mgr.handler.emit(record)
    log_path = "data/logs/omniscrobble.log.1"
    archive_file = runtime.Config.BASE_DIR / log_path
    archive_file.write_text(
        "Unattributed archive fragment\n"
        + "".join(
            f"{stamp(timestamp)} [INFO] sync: {message}\nfollow-up for {message}\n" for timestamp, message in messages
        ),
        encoding="utf-8",
    )
    original = archive_file.read_bytes()

    async with make_async_test_client(runtime.app) as client:
        client.headers["x-webhook-secret"] = "log-viewer-fixture"
        result = await client.get("/api/logs")
        assert result.status_code == 200
        for key in ("lines", "entries"):
            material = json.dumps(result.json()[key])
            assert "Skipped playback title" not in material
            assert "Viewing during pause" not in material
            assert "Earlier service record" in material
            assert "Service record between protections" in material
            assert "Service record after resume" in material

        backup = await client.get("/api/backup")
        assert backup.status_code == 200
        with zipfile.ZipFile(io.BytesIO(backup.content)) as archive:
            archived = archive.read(log_path)
        assert b"Unattributed archive fragment" not in archived
        assert b"Skipped playback title" not in archived
        assert b"Viewing during pause" not in archived
        assert b"follow-up for Earlier service record" in archived
        assert b"Service record after resume" in archived
        assert archive_file.read_bytes() == original

        manager.mark_restore_incomplete()
        assert (await client.get("/api/logs")).json()["entries"] == []


@pytest.mark.asyncio
async def test_legacy_viewing_bypasses_are_withheld_on_read_export_and_restore(runtime, monkeypatch):
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "synthetic-admin")
    monkeypatch.setattr(runtime.Config, "CONFIG_ENCRYPTION_KEY", "")
    event_path = "data/events.json"
    log_path = "data/logs/omniscrobble.log.1"
    log_file = runtime.Config.BASE_DIR / log_path
    protected_title = "Legacy excluded short"
    ordinary_title = "Independently recorded film"
    explicit_title = "Explicit rating bypass"
    excluded = {
        "event_id": "legacy-private",
        "event": "media.scrobble",
        "title": protected_title,
        "timestamp": runtime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "action": "bypassed",
        "type": "movie",
        "user": "sample",
        "device": "Excluded synthetic device",
        "server": "plex",
        "media_payload": {"ids": {"imdb": "tt1234567"}},
    }
    event_file = json.dumps(
        [
            excluded,
            {**excluded, "event_id": "excluded-duplicate", "title": ordinary_title},
            {**excluded, "event_id": "ordinary", "title": ordinary_title, "device": "TV", "action": "mark_watched"},
            {**excluded, "event_id": "rating", "event": "media.rate", "title": explicit_title, "device": "TV"},
        ]
    ).encode()
    timestamp = "2026-12-03T10:00:00Z [INFO] plex_trakt_scrobbler: "
    bypass = f"Rules filter: bypassing event 'media.scrobble' for '{protected_title}' (Duration below threshold)"
    rating = f"Rules filter: bypassing event 'media.rate' for '{explicit_title}' (Duration below threshold)"
    log_archive = (
        f"{timestamp}{bypass}\ncontinuation of excluded diagnostic\n"
        f"{timestamp}Recorded {ordinary_title}\n{timestamp}{rating}\n"
    ).encode()
    runtime.EVENTS_FILE.write_bytes(event_file)
    log_file.write_bytes(log_archive)
    runtime.reload_recent_events_in_place()
    runtime.log_mgr.handler.handle(logging.LogRecord("plex_trakt_scrobbler", logging.INFO, "", 0, bypass, (), None))
    runtime.log_mgr.handler.handle(logging.LogRecord("plex_trakt_scrobbler", logging.INFO, "", 0, rating, (), None))

    async with make_async_test_client(runtime.app) as client:
        client.cookies.set("admin_token", "synthetic-admin")
        client.headers["x-webhook-secret"] = "synthetic-admin"
        for endpoint in ("/", "/api/events", "/api/analytics/export?kind=activity&format=json"):
            response = await client.get(endpoint)
            assert response.status_code == 200
            assert ordinary_title in response.text
            assert protected_title not in response.text
            assert "excluded-duplicate" not in response.text
        logs = await client.get("/api/logs")
        assert explicit_title in logs.text
        assert protected_title not in logs.text

        post_digest = AsyncMock(return_value=httpx.Response(204))
        monkeypatch.setattr(runtime.notifier, "get_client", lambda: Mock(post=post_digest))
        monkeypatch.setattr(runtime.notifier, "_notification_route", lambda event: ({"discord"}, ""))
        monkeypatch.setattr(runtime.notifier, "_get_discord_url", lambda: "https://example.test/digest")
        digest = await client.post("/api/notifications/digest")
        assert digest.json()["dispatched_channels"] == ["discord"]
        assert digest.json()["stats"]["movies_watched"] == 1
        assert digest.json()["stats"]["top_devices"] == {"TV": 2}
        post_digest.assert_awaited_once()
        outgoing_digest = json.dumps(post_digest.await_args.kwargs["json"])
        assert ordinary_title in outgoing_digest
        assert protected_title not in outgoing_digest

        current_backup = await client.get("/api/backup")
        assert current_backup.status_code == 200
        with zipfile.ZipFile(io.BytesIO(current_backup.content)) as archive:
            assert {row["event_id"] for row in json.loads(archive.read(event_path))} == {"ordinary", "rating"}
            assert archive.read(log_path) == (f"{timestamp}Recorded {ordinary_title}\n{timestamp}{rating}\n").encode()
        assert runtime.EVENTS_FILE.read_bytes() == event_file
        assert log_file.read_bytes() == log_archive

        legacy_backup = io.BytesIO()
        with zipfile.ZipFile(legacy_backup, "w") as archive:
            archive.writestr(event_path, event_file)
            archive.writestr(log_path, log_archive)
        response = await client.post(
            "/api/restore", files={"backup_file": ("legacy.zip", legacy_backup.getvalue(), "application/zip")}
        )
        assert response.status_code == 200
        assert {row["event_id"] for row in json.loads(runtime.EVENTS_FILE.read_bytes())} == {"ordinary", "rating"}
        assert ordinary_title.encode() in log_file.read_bytes()
        assert protected_title.encode() not in log_file.read_bytes()
        assert b"continuation of excluded diagnostic" not in log_file.read_bytes()


@pytest.mark.asyncio
async def test_filtered_viewings_are_absent_from_live_diagnostics_and_backup(runtime, monkeypatch):
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "synthetic-admin")
    monkeypatch.setattr(runtime.Config, "CONFIG_ENCRYPTION_KEY", "")
    runtime.settings_mgr.update_rules_settings({"min_duration_seconds": 300, "ignore_path_patterns": ["/restricted/"]})
    notify = AsyncMock()
    monkeypatch.setattr(runtime.notifier, "dispatch", notify)
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    stop = AsyncMock(return_value={"status": "success"})
    history = AsyncMock(return_value={"status": "success"})
    monkeypatch.setattr(runtime.trakt, "scrobble_stop", stop)
    monkeypatch.setattr(runtime.trakt, "sync_history", history)
    private_short = "Excluded Short Observation"
    private_path = "Excluded Path Observation"
    ordinary = "Allowed Feature Observation"
    standalone = {"title": private_short, "action": "scrobble", "duration_ms": 90_000, "progress": 100}
    plex = {
        "event": "media.scrobble",
        "Account": {"title": "sample"},
        "Metadata": {
            "type": "movie",
            "title": private_path,
            "duration": 5_400_000,
            "Media": [{"Part": [{"file": "/restricted/synthetic.mkv"}]}],
        },
    }

    async with make_async_test_client(runtime.app) as client:
        client.cookies.set("admin_token", "synthetic-admin")
        client.headers["x-webhook-secret"] = "synthetic-admin"
        for path, source, payload in (
            ("/api/scrobble", "standalone", standalone),
            ("/webhook", "plex", plex),
        ):
            response = await client.post(path, json=payload)
            assert response.json() == {"status": "ignored", "reason": "Observation excluded by policy."}
            for dispatch in (False, True):
                replay = await client.post(
                    "/api/debug/replay", json={"source": source, "payload": payload, "dispatch": dispatch}
                )
                assert replay.json() == {"status": "filtered", "message": "Observation excluded by policy."}
        notify.assert_not_called()
        stop.assert_not_called()
        history.assert_not_called()

        allowed = await client.post("/api/scrobble", json={**standalone, "title": ordinary, "duration_ms": 5_400_000})
        assert allowed.json()["action"] == "mark_watched"
        stop.assert_awaited_once()
        history.assert_not_awaited()
        for endpoint in ("/api/debug/webhooks", "/api/events", "/api/analytics/export?kind=activity&format=json"):
            response = await client.get(endpoint)
            assert response.status_code == 200
            assert ordinary in response.text
            assert private_short not in response.text
            assert private_path not in response.text

        for endpoint in ("/api/playback", "/api/logs"):
            response = await client.get(endpoint)
            assert response.status_code == 200
            assert private_short not in response.text
            assert private_path not in response.text

        backup = await client.get("/api/backup")
        assert backup.status_code == 200
        with zipfile.ZipFile(io.BytesIO(backup.content)) as archive:
            assert ordinary.encode() in archive.read("data/events.json")
            for member in archive.namelist():
                content = archive.read(member)
                assert private_short.encode() not in content
                assert private_path.encode() not in content

        assert (await client.post("/api/events/clear")).status_code == 200
        restore = await client.post(
            "/api/restore", files={"backup_file": ("snapshot.zip", backup.content, "application/zip")}
        )
        assert restore.status_code == 200
        restored = await client.get("/api/events")
        assert restored.status_code == 200
        assert ordinary in restored.text
        assert private_short not in restored.text
        assert private_path not in restored.text

    digest = runtime.digest_mgr.generate_digest_stats()
    assert digest["movies_watched"] == 1
    assert any(ordinary in title for title in digest["top_media"])


@pytest.mark.asyncio
async def test_chunked_discrepancy_streamer(runtime):
    """Verify cursor-based discrepancy pagination on reverse_sync_mgr and /api/sync/diff endpoint."""

    client = make_async_test_client(runtime.app)

    # 1. ReverseSyncManager.get_chunked_diff
    mock_diff = [
        {
            "id": f"plex:movie:{i}",
            "title": f"Movie {i}",
            "action_recommended": "sync_to_trakt",
            "duration_ms": 5_400_000,
        }
        for i in range(10)
    ]
    with patch.object(runtime.reverse_sync_mgr, "_last_diff", mock_diff):
        chunk1 = runtime.reverse_sync_mgr.get_chunked_diff(cursor=0, limit=4)
        assert chunk1["count"] == 4
        assert chunk1["total"] == 10
        assert chunk1["cursor"] == 4
        assert chunk1["has_more"] is True
        assert chunk1["diff"][0]["id"] == "plex:movie:0"
        assert chunk1["diff"][3]["id"] == "plex:movie:3"

        chunk2 = runtime.reverse_sync_mgr.get_chunked_diff(cursor=4, limit=4)
        assert chunk2["count"] == 4
        assert chunk2["cursor"] == 8
        assert chunk2["has_more"] is True
        assert chunk2["diff"][0]["id"] == "plex:movie:4"

        chunk3 = runtime.reverse_sync_mgr.get_chunked_diff(cursor=8, limit=4)
        assert chunk3["count"] == 2
        assert chunk3["cursor"] is None
        assert chunk3["has_more"] is False

    # 2. GET /api/sync/diff with cursor and limit (Demo mode)
    res_demo = await client.get("/api/sync/diff?demo=true&cursor=0&limit=2")
    assert res_demo.status_code == 200
    d_data = res_demo.json()
    assert d_data["status"] == "ok"
    assert d_data["count"] == 2
    assert d_data["cursor"] == 2
    assert d_data["has_more"] is True

    # 3. GET /api/sync/diff with cursor and limit (Admin authenticated live)
    with (
        patch.object(runtime.Config, "WEBHOOK_SECRET", "admin_secret"),
        patch.object(runtime.reverse_sync_mgr, "scan_discrepancies", new_callable=AsyncMock) as mock_scan,
    ):
        mock_scan.return_value = mock_diff
        client.cookies.set("admin_token", "admin_secret")

        # Full diff when cursor/limit omitted
        res_full = await client.get("/api/sync/diff")
        assert res_full.status_code == 200
        assert res_full.json()["count"] == 10
        assert "cursor" not in res_full.json()

        # Chunked diff when cursor/limit provided
        res_chunked = await client.get("/api/sync/diff?cursor=2&limit=3")
        assert res_chunked.status_code == 200
        c_data = res_chunked.json()
        assert c_data["count"] == 3
        assert c_data["total"] == 10
        assert c_data["cursor"] == 5
        assert c_data["has_more"] is True
        assert c_data["diff"][0]["id"] == "plex:movie:2"


def test_webhook_debugger_unit():
    """Verify in-memory ring buffer recording, sanitization, and history management."""
    from app.services.webhook_debugger import WebhookDebugger, sanitize_headers, sanitize_payload

    # 1. Header and payload sanitization
    headers = {
        "User-Agent": "PlexMediaServer/1.32",
        "Authorization": "Bearer secret_oauth_token",
        "X-Plex-Token": "secret_plex_token",
        "X-Webhook-Secret": "my_webhook_secret",
        "Content-Type": "application/json",
    }
    clean_h = sanitize_headers(headers)
    assert clean_h["User-Agent"] == "PlexMediaServer/1.32"
    assert clean_h["Authorization"] == "[REDACTED]"
    assert clean_h["X-Plex-Token"] == "[REDACTED]"
    assert clean_h["X-Webhook-Secret"] == "[REDACTED]"

    payload = {
        "event": "media.scrobble",
        "token": "sensitive_plex_token_xyz",
        "nested": {
            "password": "secret_password",
            "api_key": "sensitive_key",
            "title": "Severance",
        },
        "list": [{"secret": "item_secret", "name": "val"}],
    }
    clean_p = sanitize_payload(payload)
    assert clean_p["event"] == "media.scrobble"
    assert clean_p["token"] == "[REDACTED]"
    assert clean_p["nested"]["password"] == "[REDACTED]"
    assert clean_p["nested"]["api_key"] == "[REDACTED]"
    assert clean_p["nested"]["title"] == "Severance"
    assert clean_p["list"][0]["secret"] == "[REDACTED]"
    assert clean_p["list"][0]["name"] == "val"

    # 2. Ring buffer operations
    debugger = WebhookDebugger(maxlen=3)
    e1 = debugger.record(
        source="plex", endpoint="/webhook", payload={"title": "Movie 1", "token": "p1"}, status="received"
    )
    e2 = debugger.record(
        source="jellyfin",
        endpoint="/webhook/jellyfin",
        payload={"Item": {"title": "Show 1"}},
        status="received",
        reason="Received with Bearer initial-credential",
    )
    assert e2["reason"] == "Received with Bearer ●●●●●●●●"
    e3 = debugger.record(
        source="emby", endpoint="/webhook/emby", payload={"Item": {"title": "Show 2"}}, status="received"
    )

    history = debugger.get_history()
    assert len(history) == 3
    assert history[0]["id"] == e3["id"]  # Most recent first
    assert history[0]["payload"]["Item"]["title"] == "Show 2"

    # Update status
    updated = debugger.update_status(e2["id"], status="processed", reason="Scrobbled successfully")
    assert updated is True
    found = debugger.get_payload(e2["id"])
    assert found is not None
    assert found["status"] == "processed"
    assert found["reason"] == "Scrobbled successfully"

    # Maxlen eviction
    debugger.record(source="radarr", endpoint="/radarr", payload={"title": "Movie 2"}, status="received")
    history_after = debugger.get_history()
    assert len(history_after) == 3
    assert debugger.get_payload(e1["id"]) is None  # e1 evicted

    # Clear
    debugger.clear()
    assert len(debugger.get_history()) == 0


def test_webhook_debugger_caps_retained_payload_size():
    from app.services.webhook_debugger import MAX_WEBHOOK_CAPTURE_BYTES, WebhookDebugger

    debugger = WebhookDebugger(maxlen=2)
    entry = debugger.record(
        source="plex",
        endpoint="/webhook",
        payload={
            "event": "media.scrobble",
            "Metadata": {"title": "Fixture title"},
            "metadata": "sensitive-fixture-value" * 5000,
        },
    )

    captured = entry["payload"]
    assert captured["_truncated"] is True
    assert entry["payload_truncated"] is True
    assert entry["event"] == "media.scrobble"
    assert entry["media_title"] == "Fixture title"
    assert "sensitive-fixture-value" not in str(captured)
    assert len(json.dumps(entry, separators=(",", ":")).encode("utf-8")) <= MAX_WEBHOOK_CAPTURE_BYTES


def test_webhook_debugger_caps_public_entry_after_status_updates():
    from app.services.webhook_debugger import MAX_WEBHOOK_CAPTURE_BYTES, WebhookDebugger

    debugger = WebhookDebugger()
    large = "x" * MAX_WEBHOOK_CAPTURE_BYTES
    entry = debugger.record(
        source=large,
        endpoint="/api/scrobble",
        payload={"title": "Fixture title", "player": large},
        headers={"user-agent": large},
    )
    assert entry["source"] == "x" * 256
    assert entry["payload_truncated"] is True
    assert len(json.dumps(entry, separators=(",", ":")).encode("utf-8")) <= MAX_WEBHOOK_CAPTURE_BYTES

    debugger.update_status(entry["id"], "processed", reason=large, decision_trace=[{"detail": large}])
    stored = debugger.get_history()[0]
    assert stored["status"] == "processed"
    assert stored["media_title"] == "Fixture title"
    assert len(json.dumps(stored, separators=(",", ":")).encode("utf-8")) <= MAX_WEBHOOK_CAPTURE_BYTES


def test_webhook_debugger_handles_deeply_nested_capture_payload():
    from app.services.webhook_debugger import WebhookDebugger

    nested = []
    for _ in range(2000):
        nested = [nested]
    entry = WebhookDebugger().record(source="plex", endpoint="/webhook", payload={"nested": nested})

    assert entry["payload"]["_truncated"] is True
    assert entry["payload"]["reason"] == "Payload could not be captured safely"


def test_analytics_threshold_stop_uses_played_duration():
    from app.services.analytics_manager import AnalyticsManager

    event = {
        "duration_ms": 120 * 60 * 1000,
        "view_offset_ms": 90 * 60 * 1000,
        "progress": "75.0%",
    }
    assert AnalyticsManager._extract_item_minutes(event, "movie", "scrobble_stop") == 90
    event["view_offset_ms"] = 0
    assert AnalyticsManager._extract_item_minutes(event, "movie", "scrobble_stop") == 90
    assert AnalyticsManager._extract_item_minutes(event, "movie", "manual_scrobble") == 120


def test_analytics_manager_unit(tmp_path, runtime):
    """Verify watch statistics aggregation, period filtering, and OmniWrapped retrospectives."""
    from app.services.analytics_manager import AnalyticsManager

    events_file = tmp_path / "test_events.json"
    stats_file = tmp_path / "test_stats.json"

    # Demo summary
    mgr = AnalyticsManager(events_file=events_file, stats_file=stats_file, config=runtime.Config)
    demo_sum = mgr.get_summary(demo=True)
    assert demo_sum["total_scrobbles"] == 182
    assert demo_sum["movies_watched"] == 42
    assert demo_sum["cowatch_ratio_percent"] == 37
    assert "Plex" in demo_sum["server_distribution"]

    # Demo OmniWrapped
    demo_wrapped = mgr.get_omniwrapped(year=2026, demo=True)
    assert demo_wrapped["year"] == 2026
    assert "OmniWrapped" in demo_wrapped["headline"]
    assert demo_wrapped["archetype"] in [
        "The Living Room Co-Watcher",
        "The Silver Screen Cinephile",
        "The Grand Homelab Binger",
        "The Curated Media Connoisseur",
    ]
    assert demo_wrapped["total_scrobbles"] == 182

    # Real data calculation
    import datetime

    now = datetime.datetime.now()
    now_str = now.strftime("%Y-%m-%d %H:%M:%S")
    events_data = [
        {
            "timestamp": now_str,
            "action": "scrobble (100.0%)",
            "type": "movie",
            "title": "Dune: Part Two",
            "details": "Plex Scrobbler",
            "player": "Apple TV",
            "cowatch_status": {"synced": False},
        },
        {
            "timestamp": now_str,
            "action": "scrobble (100.0%)",
            "type": "episode",
            "title": "Severance S01E01",
            "details": "Jellyfin Scrobbler",
            "player": "Shield TV",
            "cowatch_status": {"synced": True, "reason": "Whitelisted"},
        },
        {
            "timestamp": now_str,
            "action": "rating",
            "type": "movie",
            "title": "Dune: Part Two",
            "rating": 9,
        },
    ]
    with open(events_file, "w", encoding="utf-8") as f:
        json.dump(events_data, f)

    summary = mgr.get_summary(period="all")
    assert summary["total_scrobbles"] == 2
    assert summary["movies_watched"] == 1
    assert summary["episodes_watched"] == 1
    assert summary["ratings_submitted"] == 1
    assert summary["cowatch_ratio_percent"] > 0
    assert "Plex" in summary["server_distribution"]
    assert "Jellyfin" in summary["server_distribution"]

    wrapped = mgr.get_omniwrapped(year=2026)
    assert wrapped["movies_watched"] == 1
    assert wrapped["episodes_watched"] == 1
    assert wrapped["cowatch_breakdown"]["shared_hours"] > 0


@pytest.mark.asyncio
async def test_webhook_debugger_and_replay_endpoints(runtime):
    """Verify REST API endpoints for /api/debug/webhooks and /api/debug/replay."""
    client = make_async_test_client(runtime.app)

    # 1. Access control when WEBHOOK_SECRET is active
    with patch.object(runtime.Config, "WEBHOOK_SECRET", "admin_secret"):
        # Unauthorized without admin token
        res_unauth = await client.get("/api/debug/webhooks")
        assert res_unauth.status_code == 403

        res_del_unauth = await client.delete("/api/debug/webhooks")
        assert res_del_unauth.status_code == 403

        res_rep_unauth = await client.post("/api/debug/replay", json={"source": "plex", "payload": {}})
        assert res_rep_unauth.status_code == 403

        # Demo mode bypasses authorization
        res_demo = await client.get("/api/debug/webhooks?demo=true")
        assert res_demo.status_code == 200
        assert "webhooks" in res_demo.json()
        assert len(res_demo.json()["webhooks"]) > 0

        # Authorized with admin cookie
        client.cookies.set("admin_token", "admin_secret")
        res_auth = await client.get("/api/debug/webhooks")
        assert res_auth.status_code == 200

        # Delete / clear buffer
        res_del = await client.delete("/api/debug/webhooks")
        assert res_del.status_code == 200
        assert res_del.json()["status"] == "ok"

        # Replay dry-run simulation
        replay_plex = {
            "source": "plex",
            "dispatch": False,
            "payload": {
                "event": "media.scrobble",
                "Account": {"title": "selits"},
                "Metadata": {
                    "type": "movie",
                    "title": "Replay Sci-Fi Movie",
                    "year": 2026,
                    "librarySectionTitle": "Movies",
                },
                "Player": {"title": "Living Room TV"},
            },
        }
        res_rep_sim = await client.post("/api/debug/replay", json=replay_plex)
        assert res_rep_sim.status_code == 200
        data_sim = res_rep_sim.json()
        assert data_sim["status"] == "simulated"
        assert data_sim["parsed"]["title"] == "Replay Sci-Fi Movie"

        # Replay with unsupported source
        res_rep_bad = await client.post("/api/debug/replay", json={"source": "unknown_app", "payload": {}})
        assert res_rep_bad.status_code == 200
        assert res_rep_bad.json()["status"] == "error"

        # Replay standalone player payload
        replay_standalone = {
            "source": "standalone",
            "dispatch": False,
            "payload": {
                "title": "Standalone Stream",
                "media_type": "movie",
                "year": 2025,
                "player": "Infuse",
            },
        }
        res_rep_st = await client.post("/api/debug/replay", json=replay_standalone)
        assert res_rep_st.status_code == 200
        assert res_rep_st.json()["status"] == "simulated"
        assert res_rep_st.json()["parsed"]["title"] == "Standalone Stream"


@pytest.mark.asyncio
async def test_analytics_endpoints_and_dashboard_integration(runtime):
    """Verify /api/analytics/summary, /api/analytics/wrapped, and dashboard rendering."""
    client = make_async_test_client(runtime.app)

    # 1. GET /api/analytics/summary
    res_sum = await client.get("/api/analytics/summary?period=all&demo=true")
    assert res_sum.status_code == 200
    sum_data = res_sum.json()
    assert "total_watch_hours" in sum_data
    assert "server_distribution" in sum_data
    assert "top_shows" in sum_data

    # 2. GET /api/analytics/wrapped
    res_wrp = await client.get("/api/analytics/wrapped?year=2026&demo=true")
    assert res_wrp.status_code == 200
    wrp_data = res_wrp.json()
    assert wrp_data["year"] == 2026
    assert "archetype" in wrp_data
    assert "cowatch_breakdown" in wrp_data

    # 3. Dashboard rendering includes Analytics Card and Inspector Modal
    res_dash = await client.get("/")
    assert res_dash.status_code == 200
    html = res_dash.text
    assert "Personal Analytics & Viewing Habits" in html
    assert "OmniWrapped" in html
    assert "webhook-debugger-modal" in html
    assert "omniwrapped-modal" in html


def test_webhook_debugger_redaction_comprehensive():
    """Verify that all variants of secrets/credentials in headers and payloads are redacted."""
    from app.services.webhook_debugger import sanitize_headers, sanitize_payload

    headers = {
        "ApiKey": "abc-key",
        "accessToken": "bearer-token",
        "Proxy-Authorization": "Basic 123",
        "X-Api-Key": "xyz-key",
        "X-Emby-Token": "emby-token",
        "Set-Cookie": "session=123",
        "Normal-Header": "Normal-Value",
    }
    cleaned_h = sanitize_headers(headers)
    assert cleaned_h["ApiKey"] == "[REDACTED]"
    assert cleaned_h["accessToken"] == "[REDACTED]"
    assert cleaned_h["Proxy-Authorization"] == "[REDACTED]"
    assert cleaned_h["X-Api-Key"] == "[REDACTED]"
    assert cleaned_h["X-Emby-Token"] == "[REDACTED]"
    assert cleaned_h["Set-Cookie"] == "[REDACTED]"
    assert cleaned_h["Normal-Header"] == "Normal-Value"

    payload = {
        "apiKey": "123",
        "api_key": "456",
        "oauth_token": "789",
        "admin_password": "pass",
        "user_passwd": "pw",
        "client_secret": "sec",
        "credentials": {"cert": "data"},
        "title": "Inception",
    }
    cleaned_p = sanitize_payload(payload)
    assert cleaned_p["apiKey"] == "[REDACTED]"
    assert cleaned_p["api_key"] == "[REDACTED]"
    assert cleaned_p["oauth_token"] == "[REDACTED]"
    assert cleaned_p["admin_password"] == "[REDACTED]"
    assert cleaned_p["user_passwd"] == "[REDACTED]"
    assert cleaned_p["client_secret"] == "[REDACTED]"
    assert cleaned_p["credentials"] == "[REDACTED]"
    assert cleaned_p["title"] == "Inception"


@pytest.mark.asyncio
async def test_replay_dispatch_security_gate(runtime):
    """Verify that dispatching replayed webhooks requires strict admin authorization."""
    client = make_async_test_client(runtime.app)
    with patch.object(runtime.Config, "WEBHOOK_SECRET", "admin_secret"):
        body = {
            "source": "standalone",
            "dispatch": True,
            "payload": {
                "title": "Replay Movie",
                "media_type": "movie",
                "action": "scrobble",
            },
        }

        # 1. Non-admin with ?demo=true attempting dispatch should get 403 Forbidden
        res_demo_dispatch = await client.post("/api/debug/replay?demo=true", json=body)
        assert res_demo_dispatch.status_code == 403
        assert "Admin authorization required" in res_demo_dispatch.json()["detail"]

        # 2. Non-admin with ?demo=true with dispatch=False (dry-run simulation) is allowed
        body_sim = dict(body, dispatch=False)
        res_demo_sim = await client.post("/api/debug/replay?demo=true", json=body_sim)
        assert res_demo_sim.status_code == 200
        assert res_demo_sim.json()["status"] == "simulated"

        # 3. Admin with cookie can dispatch
        client.cookies.set("admin_token", "admin_secret")
        with patch.object(runtime, "process_media_event", new_callable=AsyncMock) as mock_pme:
            mock_pme.return_value = {"status": "scrobbled"}
            res_admin_dispatch = await client.post("/api/debug/replay", json=body)
            assert res_admin_dispatch.status_code == 200
            assert res_admin_dispatch.json()["status"] == "dispatched"
            assert mock_pme.await_count == 1


def test_analytics_privacy_masking_and_calendar_filtering(tmp_path, runtime):
    """Verify non-admin privacy masking for devices/partner and dynamic year calendar filtering."""
    from app.services.analytics_manager import AnalyticsManager

    events_data = [
        {
            "action": "scrobble",
            "media_type": "episode",
            "title": "Better Call Saul S01E01",
            "player": "Living Room Shield TV",
            "server": "plex",
            "cowatch_reason": "eligible: matched user and device",
            "timestamp": "2025-06-15T12:00:00Z",
            "duration": 50,
            "genres": ["Crime", "Drama"],
        },
        {
            "action": "scrobble",
            "media_type": "episode",
            "title": "The Simpsons S35E01",
            "player": "Bedroom Apple TV",
            "server": "jellyfin",
            "cowatch_reason": "Ineligible: device not whitelisted",
            "timestamp": "2026-03-10T12:00:00Z",
            "duration": 22,
            "genres": ["Animation", "Comedy"],
        },
    ]

    events_file = tmp_path / "events.json"
    events_file.write_text(json.dumps(events_data), encoding="utf-8")

    with patch.object(runtime.Config, "CO_WATCH_USER", "jane_doe"):
        am = AnalyticsManager(events_file=events_file, stats_file=tmp_path / "stats.json", config=runtime.Config)

        # Calendar year 2025: should only include Better Call Saul
        sum_2025 = am.get_summary(period="all", year=2025, is_admin=True)
        assert sum_2025["episodes_watched"] == 1
        assert sum_2025["top_shows"][0]["show"] == "Better Call Saul"
        assert sum_2025["top_genres"][0]["genre"] == "Crime"
        assert sum_2025["cowatch_hours"] > 0

        # Calendar year 2026: should only include The Simpsons
        sum_2026 = am.get_summary(period="all", year=2026, is_admin=True)
        assert sum_2026["episodes_watched"] == 1
        assert sum_2026["top_shows"][0]["show"] == "The Simpsons"
        assert sum_2026["cowatch_hours"] == 0  # Ineligible was correctly not counted as cowatch

        # Non-admin privacy masking
        sum_masked = am.get_summary(period="all", year=2025, is_admin=False)
        assert sum_masked["top_devices"][0]["device"] == "Player 1"

        wrapped_masked = am.get_omniwrapped(year=2025, is_admin=False)
        assert wrapped_masked["cowatch_breakdown"]["partner_user"] == "ja****"

        # Admin unmasked
        wrapped_admin = am.get_omniwrapped(year=2025, is_admin=True)
        assert wrapped_admin["cowatch_breakdown"]["partner_user"] == "jane_doe"


@pytest.mark.asyncio
async def test_webhook_error_marks_debugger_entry_with_redacted_metadata(runtime):
    """Keep the processing reason visible and scrub credentials from the captured diagnostic record."""

    client = make_async_test_client(runtime.app, raise_server_exceptions=False)

    runtime.webhook_debugger.clear()

    payload = {
        "event": "media.scrobble",
        "Account": {"title": "selits"},
        "Metadata": {
            "type": "movie",
            "title": "The Bearer of Bad News",
            "year": 2026,
            "librarySectionTitle": "Movies",
            "playbackUrl": "/stream?token=payload-credential&part=1",
            "diagnostic": "Authorization: Bearer player+secret/=",
        },
        "Player": {"title": "Living Room TV"},
    }

    with (
        patch.object(runtime.Config, "WEBHOOK_SECRET", "app-debugger-credential"),
        patch.object(runtime.Config, "PLEX_ALLOWED_USERS", ["selits"]),
        patch.object(runtime.settings_mgr, "is_server_enabled", return_value=True),
        patch.object(
            runtime,
            "process_media_event",
            side_effect=RuntimeError(
                "Simulated pipeline crash for app-debugger-credential with Bearer provider+secret/="
            ),
        ),
    ):
        res = await client.post(
            "/webhook",
            data={"payload": json.dumps(payload)},
            headers={"x-webhook-secret": "app-debugger-credential", "referer": "/dashboard?token=header-credential"},
        )
        assert res.status_code == 500
        client.cookies.set("admin_token", "app-debugger-credential")
        inspector = await client.get("/api/debug/webhooks")

    assert inspector.status_code == 200
    history = inspector.json()["webhooks"]
    assert len(history) > 0
    latest = history[0]
    assert latest["status"] == "error"
    assert latest["reason"] == "Simulated pipeline crash for ●●●●●●●● with Bearer ●●●●●●●●"
    assert latest["headers"]["referer"] == "/dashboard?token=●●●●●●●●"
    assert latest["headers"]["x-webhook-secret"] == "[REDACTED]"
    assert latest["payload"]["Metadata"]["playbackUrl"] == "/stream?token=●●●●●●●●&part=1"
    assert latest["payload"]["Metadata"]["diagnostic"] == "Authorization: Bearer ●●●●●●●●"
    assert latest["payload"]["Metadata"]["title"] == "The Bearer of Bad News"
    assert latest["media_title"] == "The Bearer of Bad News"


def test_analytics_ignores_non_watch_events(tmp_path, runtime):
    """Start/pause/bypassed/unscrobble/collection events must not count as completed watches."""
    import datetime

    from app.services.analytics_manager import AnalyticsManager

    events_file = tmp_path / "events.json"
    stats_file = tmp_path / "stats.json"
    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def ev(action, **extra):
        base = {"timestamp": now_str, "action": action, "type": "movie", "title": "Film (2024)", "duration_ms": 6000000}
        base.update(extra)
        return base

    # events.json is newest-first; the unscrobble is the oldest event so it has no earlier watch to cancel
    events_file.write_text(
        json.dumps(
            [
                ev("scrobble_start"),
                ev("scrobble_pause"),
                ev("playback_stopped"),
                ev("bypassed"),
                ev("manual_start"),
                ev("collection"),
                ev("skipped_media.play"),
                ev("scrobble_stop"),
                ev("mark_watched"),
                ev("manual_scrobble"),
                ev("unscrobble"),
            ]
        ),
        encoding="utf-8",
    )

    summary = AnalyticsManager(events_file=events_file, stats_file=stats_file, config=runtime.Config).get_summary(
        period="all"
    )
    assert summary["total_scrobbles"] == 3
    assert summary["total_watch_formatted"] == "5h 0m"  # 3 x 100 min


def test_analytics_unscrobble_cancels_matching_watch(tmp_path, runtime):
    """An unscrobble cancels the older matching watch; a newer rewatch and other titles are kept."""
    import datetime

    from app.services.analytics_manager import AnalyticsManager

    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def ev(action, title):
        return {"timestamp": now_str, "action": action, "type": "movie", "title": title, "duration_ms": 6000000}

    # events.json is stored newest-first
    events_file = tmp_path / "events.json"
    events_file.write_text(
        json.dumps(
            [
                ev("mark_watched", "Film A (2024)"),  # newest: rewatch, kept
                ev("unscrobble", "Film A (2024)"),  # undoes the older watch below
                ev("mark_watched", "Film A (2024)"),  # cancelled
                ev("mark_watched", "Film B (2023)"),  # unrelated, kept
            ]
        ),
        encoding="utf-8",
    )

    summary = AnalyticsManager(
        events_file=events_file, stats_file=tmp_path / "stats.json", config=runtime.Config
    ).get_summary(period="all")
    assert summary["total_scrobbles"] == 2
    assert summary["unique_titles"] == 2
    assert summary["total_watch_formatted"] == "3h 20m"  # 2 x 100 min


def test_load_scrobble_stats_backfills_watch_minutes(tmp_path, monkeypatch, runtime):
    """Legacy stats.json without watch_minutes is backfilled from lifetime counts on upgrade."""

    legacy = tmp_path / "stats.json"
    legacy.write_text(
        json.dumps({"total": 10, "movies": 4, "episodes": 6, "ratings": 1, "collections": 0}), encoding="utf-8"
    )
    monkeypatch.setattr(runtime, "STATS_FILE", legacy)
    assert runtime.load_scrobble_stats()["watch_minutes"] == 4 * 90 + 6 * 35

    legacy.write_text(json.dumps({"total": 10, "movies": 4, "episodes": 6, "watch_minutes": 123}), encoding="utf-8")
    assert runtime.load_scrobble_stats()["watch_minutes"] == 123
