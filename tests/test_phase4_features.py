"""Tests for Phase 4 features: First-Run Wizard, Wrapped/Per-Member Digests, Encrypted Snapshots, and Beta Self-Test."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from app.services.analytics_manager import AnalyticsManager
from app.services.crypto_manager import decrypt_bytes, is_encrypted_payload
from app.services.digest_manager import DigestManager
from tests.helpers import make_async_test_client


@pytest.mark.asyncio
async def test_onboarding_status_and_wizard_rendering(runtime, monkeypatch) -> None:
    monkeypatch.setattr(runtime.Config, "ALLOW_OPEN_ADMIN", False)
    async with make_async_test_client(runtime.app) as client:
        unauth = await client.get("/api/onboarding/status")
        assert unauth.status_code == 401

        demo = await client.get("/api/onboarding/status?demo=true")
        assert demo.status_code == 200
        assert demo.json()["needs_setup"] is False

    monkeypatch.setattr(runtime.Config, "ALLOW_OPEN_ADMIN", True)
    monkeypatch.setattr(runtime.settings_mgr, "is_server_enabled", lambda _srv: False)
    monkeypatch.setattr(
        runtime.multi_tracker,
        "tracker_states",
        lambda _client=None: {
            "trakt": "unconfigured",
            "simkl": "unconfigured",
            "anilist": "unconfigured",
            "mal": "unconfigured",
            "tmdb": "unconfigured",
            "letterboxd": "unconfigured",
        },
    )
    async with make_async_test_client(runtime.app) as client:
        status = await client.get("/api/onboarding/status")
        assert status.status_code == 200
        body = status.json()
        assert body["needs_setup"] is True
        assert body["steps"]["server_ready"] is False
        assert body["steps"]["tracker_ready"] is False

        html_admin = await client.get("/")
        assert html_admin.status_code == 200
        assert 'id="card-first-run-wizard"' in html_admin.text

        html_demo = await client.get("/demo")
        assert html_demo.status_code == 200
        assert 'id="card-first-run-wizard"' not in html_demo.text


def test_wrapped_summary_month_year_and_streak(tmp_path: Path) -> None:
    events_file = tmp_path / "events.json"
    events = [
        {
            "timestamp": "2026-12-01 20:00:00",
            "action": "scrobble_stop",
            "type": "movie",
            "title": "Dune",
            "user": "alice",
            "server": "plex",
        },
        {
            "timestamp": "2026-12-02 21:00:00",
            "action": "scrobble_stop",
            "type": "episode",
            "title": "Severance S02E01",
            "show_title": "Severance",
            "user": "alice",
            "server": "plex",
        },
        {
            "timestamp": "2026-12-03 21:00:00",
            "action": "scrobble_stop",
            "type": "episode",
            "title": "Severance S02E02",
            "show_title": "Severance",
            "user": "alice",
            "server": "jellyfin",
        },
        {
            "timestamp": "2026-12-03 22:00:00",
            "action": "rate",
            "type": "movie",
            "title": "Dune",
            "user": "alice",
            "server": "plex",
        },
        {
            "timestamp": "2026-12-04 20:00:00",
            "action": "scrobble_stop",
            "type": "movie",
            "title": "Bob Movie",
            "user": "bob",
            "server": "plex",
        },
    ]
    events_file.write_text(json.dumps(events), encoding="utf-8")

    mgr = AnalyticsManager(events_file=events_file, stats_file=tmp_path / "stats.json")
    wrapped = mgr.get_wrapped_summary("month", year=2026, month=12, profile_username="alice", is_admin=True)
    assert wrapped["label"] == "December 2026"
    assert wrapped["total_scrobbles"] == 3
    assert wrapped["movies_watched"] == 1
    assert wrapped["episodes_watched"] == 2
    assert wrapped["ratings_count"] == 1
    assert wrapped["longest_streak_days"] == 3
    assert wrapped["top_movies"][0]["title"] == "Dune"
    assert wrapped["top_shows"][0]["title"] == "Severance"
    assert wrapped["top_shows"][0]["count"] == 2
    assert wrapped["top_server"] == "Plex"

    with pytest.raises(ValueError, match="month"):
        mgr.get_wrapped_summary("month", year=2026, month=13)
    with pytest.raises(ValueError, match="period"):
        mgr.get_wrapped_summary("decade")


def test_wrapped_summary_ignores_rolling_cutoff_for_explicit_dates(tmp_path: Path) -> None:
    """Explicit start_date/end_date windows must not be truncated by rolling 30-day cutoffs."""
    import datetime as dt

    events_file = tmp_path / "events.json"
    events_file.write_text(
        json.dumps(
            [
                {
                    "timestamp": "2026-01-10 20:00:00",
                    "action": "scrobble_stop",
                    "type": "movie",
                    "title": "January Movie",
                    "user": "alice",
                    "server": "plex",
                },
                {
                    "timestamp": "2026-12-01 20:00:00",
                    "action": "scrobble_stop",
                    "type": "movie",
                    "title": "Dec First Movie",
                    "user": "alice",
                    "server": "plex",
                },
            ]
        ),
        encoding="utf-8",
    )
    fixed_clock = lambda: dt.datetime(2026, 12, 31, 23, 59, 0, tzinfo=dt.timezone.utc).timestamp()  # noqa: E731
    mgr = AnalyticsManager(events_file=events_file, stats_file=tmp_path / "stats.json", clock=fixed_clock)

    jan = mgr.get_wrapped_summary("month", year=2026, month=1, profile_username="alice", is_admin=True)
    assert jan["total_scrobbles"] == 1
    assert jan["movies_watched"] == 1

    dec = mgr.get_wrapped_summary("month", year=2026, month=12, profile_username="alice", is_admin=True)
    assert dec["total_scrobbles"] == 1
    assert dec["movies_watched"] == 1


@pytest.mark.asyncio
async def test_wrapped_api_and_per_member_digest(runtime, monkeypatch) -> None:
    monkeypatch.setattr(runtime.Config, "ALLOW_OPEN_ADMIN", True)
    async with make_async_test_client(runtime.app) as client:
        demo = await client.get("/api/analytics/wrapped?period=year&demo=true")
        assert demo.status_code == 200
        assert demo.json()["period"] == "year"

        bad = await client.get("/api/analytics/wrapped?period=invalid")
        assert bad.status_code == 400

        bad_days = await client.post("/api/notifications/digest?days=500")
        assert bad_days.status_code == 400

        demo_digest = await client.post("/api/notifications/digest?days=30&profile=alice&demo=true")
        assert demo_digest.status_code == 200
        assert demo_digest.json()["stats"]["window_days"] == 30
        assert demo_digest.json()["stats"]["profile"] == "alice"

    digest = DigestManager()
    assert "@alice" in digest.format_plain_digest(
        {"start_date": "Dec 01", "end_date": "Dec 07, 2026", "profile": "alice"}
    )


@pytest.mark.asyncio
async def test_encrypted_backup_snapshot_header_and_roundtrip(runtime, monkeypatch) -> None:
    monkeypatch.setattr(runtime.Config, "ALLOW_OPEN_ADMIN", True)
    passphrase = "phase4-strong-test-passphrase"
    async with make_async_test_client(runtime.app) as client:
        snap = await client.post(
            "/api/backup/snapshots",
            headers={"X-Backup-Passphrase": passphrase},
        )
        assert snap.status_code == 200
        created_name = snap.json()["created"]
        assert created_name.endswith(".json")
        snap_path = Path(runtime.Config.BASE_DIR) / "data" / "backups" / created_name
        envelope = json.loads(snap_path.read_text(encoding="utf-8"))
        assert is_encrypted_payload(envelope) is True

        raw_zip = decrypt_bytes(envelope, passphrase)
        assert raw_zip.startswith(b"PK")
        with pytest.raises(ValueError, match="decrypt"):
            decrypt_bytes(envelope, "wrong-passphrase")

        export_resp = await client.get("/api/backup", headers={"X-Backup-Passphrase": passphrase})
        assert export_resp.status_code == 200
        export_env = json.loads(export_resp.content)
        assert is_encrypted_payload(export_env) is True

        preview_resp = await client.post(
            "/api/restore/preview",
            files={"backup_file": ("backup.json", export_resp.content, "application/json")},
            data={"passphrase": passphrase},
        )
        assert preview_resp.status_code == 200


@pytest.mark.asyncio
async def test_beta_self_test_diagnostics_auth_demo_and_live_letterboxd(runtime, monkeypatch) -> None:
    monkeypatch.setattr(runtime.Config, "ALLOW_OPEN_ADMIN", False)
    async with make_async_test_client(runtime.app) as client:
        unauth = await client.post("/api/diagnostics/self-test", json={"integration": "all"})
        assert unauth.status_code == 401

        demo = await client.post("/api/diagnostics/self-test?demo=true", json={"integration": "all"})
        assert demo.status_code == 200
        assert demo.json()["summary"]["verified_ready"] == 6

    monkeypatch.setattr(runtime.Config, "ALLOW_OPEN_ADMIN", True)
    async with make_async_test_client(runtime.app) as client:
        bad = await client.post("/api/diagnostics/self-test", json={"integration": "unknown"})
        assert bad.status_code == 400

    # Live non-destructive Letterboxd smoke test
    monkeypatch.setattr(runtime.letterboxd, "is_enabled", lambda: True)
    diagnostics = runtime._recovery_diagnostics()
    lb_res = await diagnostics.run_beta_self_test("letterboxd")
    assert lb_res["results"][0]["verdict"] == "verified_ready"
    assert any(c["name"] == "metadata_read" and c["status"] == "pass" for c in lb_res["results"][0]["checks"])

    # Credential redaction on failing connection check
    fake_client = AsyncMock(return_value={"status": "failed", "message": "HTTP 401 token=supersecret123"})
    monkeypatch.setattr(
        runtime.settings_mgr,
        "get_reconciliation_settings",
        lambda: {
            "jellyfin_url": "http://jf.example.test:8096",
            "jellyfin_token": "supersecret123",
        },
    )
    jf_res = await diagnostics.run_beta_self_test("jellyfin", test_media_server=fake_client)
    assert jf_res["results"][0]["verdict"] == "failed"
    assert "supersecret123" not in json.dumps(jf_res)


@pytest.mark.asyncio
async def test_wrapped_requires_auth_and_cancels_unscrobble(runtime, tmp_path: Path, monkeypatch) -> None:
    from app.services.dashboard_auth_manager import DashboardPrincipal

    monkeypatch.setattr(runtime.Config, "ALLOW_OPEN_ADMIN", False)
    async with make_async_test_client(runtime.app) as client:
        unauth = await client.get("/api/analytics/wrapped?period=month")
        assert unauth.status_code == 401

        demo = await client.get("/api/analytics/wrapped?period=month&demo=true")
        assert demo.status_code == 200

    # Member principal cannot view another profile even with ?profile=bob
    monkeypatch.setattr(
        runtime,
        "get_dashboard_principal",
        lambda _req: DashboardPrincipal(username="alice", role="member", source="local_account"),
    )
    async with make_async_test_client(runtime.app) as client:
        member_resp = await client.get("/api/analytics/wrapped?period=month&profile=bob")
        assert member_resp.status_code == 200
        assert member_resp.json()["profile"] == "alice"

    # Unscrobble events (newest-first) cancel out matching completed watches
    events_file = tmp_path / "unscrobble_events.json"
    events_file.write_text(
        json.dumps(
            [
                {
                    "timestamp": "2026-12-05 21:00:00",
                    "action": "unscrobble",
                    "type": "movie",
                    "title": "Oops Movie",
                    "user": "alice",
                    "server": "plex",
                },
                {
                    "timestamp": "2026-12-05 20:00:00",
                    "action": "scrobble_stop",
                    "type": "movie",
                    "title": "Oops Movie",
                    "user": "alice",
                    "server": "plex",
                },
                {
                    "timestamp": "2026-12-01 20:00:00",
                    "action": "scrobble_stop",
                    "type": "movie",
                    "title": "Kept Movie",
                    "user": "alice",
                    "server": "plex",
                },
            ]
        ),
        encoding="utf-8",
    )
    mgr = AnalyticsManager(events_file=events_file, stats_file=tmp_path / "stats.json")
    wrapped = mgr.get_wrapped_summary("month", year=2026, month=12, profile_username="alice", is_admin=True)
    assert wrapped["total_scrobbles"] == 1
    assert [m["title"] for m in wrapped["top_movies"]] == ["Kept Movie"]
    assert wrapped["longest_streak_days"] == 1


@pytest.mark.asyncio
async def test_beta_self_test_tmdb_real_client_and_bundle_redaction(runtime, monkeypatch) -> None:
    diagnostics = runtime._recovery_diagnostics()
    tmdb_res = await diagnostics.run_beta_self_test("tmdb")
    assert tmdb_res["results"][0]["integration"] == "tmdb"
    assert tmdb_res["results"][0]["verdict"] in {"not_configured", "partial", "verified_ready", "failed"}
    # Must never crash with AttributeError on TMDbClient.is_enabled
    assert not any(c["name"] == "error" for c in tmdb_res["results"][0]["checks"])

    # Verify _build_bundle_redactor scrubs raw IPs and URLs too
    fake_client = AsyncMock(
        return_value={"status": "failed", "message": "Cannot reach http://192.168.1.50:8096/System/Info"}
    )
    monkeypatch.setattr(
        runtime.settings_mgr,
        "get_reconciliation_settings",
        lambda: {"jellyfin_url": "http://192.168.1.50:8096", "jellyfin_token": "baretok999"},
    )
    jf_res = await diagnostics.run_beta_self_test("jellyfin", test_media_server=fake_client)
    serialized = json.dumps(jf_res)
    assert "192.168.1.50" not in serialized
    assert "baretok999" not in serialized
