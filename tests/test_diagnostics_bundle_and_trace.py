"""Tests for OPS-1 redacted diagnostic support bundle and OPS-2 decision pipeline trace."""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch
from urllib.parse import quote

import httpx
import pytest

from app.plex_parser import ParsedMedia, parse_plex_webhook
from app.services.dashboard_auth_manager import DashboardPrincipal


def make_async_test_client(app, **kwargs):
    raise_server_exceptions = kwargs.pop("raise_server_exceptions", True)
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=raise_server_exceptions, client=("testclient", 50000))
    return httpx.AsyncClient(transport=transport, base_url="http://testserver", **kwargs)


def _plex_movie_payload(
    *,
    event: str = "media.stop",
    title: str = "Dune: Part Two",
    year: int = 2024,
    progress: float = 64.2,
    user: str = "alice",
    library: str = "Movies",
    duration_ms: int = 9_960_000,
    rating_key: str = "99001",
    imdb_id: str = "tt15239678",
) -> dict:
    return {
        "event": event,
        "user": True,
        "Account": {"id": 1, "title": user},
        "Server": {"title": "HomePlex", "uuid": "plex-server-uuid-1"},
        "Player": {"title": "Living Room Apple TV", "uuid": "player-uuid-1", "local": True},
        "Metadata": {
            "librarySectionType": "movie",
            "librarySectionTitle": library,
            "type": "movie",
            "ratingKey": rating_key,
            "title": title,
            "year": year,
            "duration": duration_ms,
            "viewOffset": int(duration_ms * (progress / 100.0)),
            "Guid": [{"id": f"imdb://{imdb_id}"}],
        },
    }


@pytest.mark.asyncio
async def test_diagnostics_bundle_requires_admin_and_supports_demo_mode(runtime):
    client = make_async_test_client(runtime.app)
    with patch.object(runtime.Config, "WEBHOOK_SECRET", "super_secret_admin_token"):
        unauth = await client.get("/api/diagnostics/bundle")
        assert unauth.status_code == 401

        demo_resp = await client.get("/api/diagnostics/bundle?demo=true")
        assert demo_resp.status_code == 200
        assert 'filename="omniscrobble-diagnostics-demo.json"' in demo_resp.headers["content-disposition"]
        assert "no-store" in demo_resp.headers["cache-control"]
        demo_data = demo_resp.json()
        assert demo_data["demo"] is True
        assert demo_data["bundle_version"] == 1
        assert "runtime" in demo_data and "schema_versions" in demo_data and "feature_flags" in demo_data

        admin_resp = await client.get("/api/diagnostics/bundle?token=super_secret_admin_token")
        assert admin_resp.status_code == 200
        assert 'attachment; filename="omniscrobble-diagnostics-' in admin_resp.headers["content-disposition"]
        assert "no-store" in admin_resp.headers["cache-control"]
        data = admin_resp.json()
        assert data["bundle_version"] == 1
        assert "generated_at" in data
        assert "included" in data["redaction_notice"] and "excluded" in data["redaction_notice"]
        assert data["runtime"]["app_version"] == runtime.APP_VERSION
        assert data["runtime"]["git_sha"] is None
        assert data["plex_playback_poll"] == {"state": "not_sampled"}
        assert data["runtime"]["runtime_mode"] in {"docker", "host"}
        assert {"queue_db", "incognito_db", "watch_lists_json", "settings_json"} <= data["schema_versions"].keys()
        assert data["schema_versions"]["incognito_db"]["coverage"] == "complete"
        assert {
            "servers",
            "trackers",
            "scrobble_mode",
            "thresholds",
            "multi_server_mirroring",
            "webhook_secret_enabled",
            "allow_open_admin",
            "cookie_samesite",
        } <= data["feature_flags"].keys()
        assert data["feature_flags"]["webhook_secret_enabled"] is True
        assert "super_secret_admin_token" not in json.dumps(data)


@pytest.mark.asyncio
async def test_diagnostics_bundle_includes_only_a_valid_deployment_git_sha(runtime, monkeypatch):
    monkeypatch.setattr(runtime, "is_admin_request", lambda _request: True)
    monkeypatch.setenv("OMNISCROBBLE_GIT_SHA", "ABCDEF0123456789ABCDEF0123456789ABCDEF01")
    async with make_async_test_client(runtime.app) as client:
        valid = await client.get("/api/diagnostics/bundle")
        assert valid.status_code == 200
        assert valid.json()["runtime"]["git_sha"] == "abcdef0123456789abcdef0123456789abcdef01"

        monkeypatch.setenv("OMNISCROBBLE_GIT_SHA", "private-hostname-and-token")
        invalid = await client.get("/api/diagnostics/bundle")
        assert invalid.status_code == 200
        assert invalid.json()["runtime"]["git_sha"] is None
        assert "private-hostname-and-token" not in invalid.text


@pytest.mark.asyncio
async def test_diagnostics_bundle_aggregates_visible_delivery_outcomes_without_identity(runtime, monkeypatch):
    monkeypatch.setattr(runtime, "is_admin_request", lambda _request: True)
    runtime.recent_events.clear()
    runtime.recent_events.extend(
        [
            {
                "event_id": "visible-event",
                "operation_id": "a" * 24,
                "action": "media.scrobble",
                "title": "Private title",
                "user": "Private owner",
                "tracker_delivery": {"trakt": "failed", "partner-profile:simkl": "success"},
                "tracker_delivery_details": {
                    "trakt": {
                        "state": "failed",
                        "category": "transient",
                        "http_status": 503,
                        "retryable": True,
                        "retry_disposition": "confirm_history",
                    },
                    "partner-profile:simkl": {
                        "state": "success",
                        "category": "delivered",
                        "http_status": 200,
                        "retryable": False,
                        "retry_disposition": "none",
                    },
                },
            },
            {
                "event_id": "protected-event",
                "title": "Incognito title",
                "user": "Incognito owner",
                "tracker_delivery": {"trakt": "success"},
                "tracker_delivery_details": {"trakt": {"state": "success"}},
            },
        ]
    )
    monkeypatch.setattr(
        runtime.incognito_mgr,
        "visible_activity",
        lambda events: [event for event in events if event.get("event_id") == "visible-event"],
    )
    async with make_async_test_client(runtime.app) as client:
        response = await client.get("/api/diagnostics/bundle")

    summary = response.json()["delivery_summary"]
    assert response.status_code == 200
    assert summary == {
        "state": "available",
        "events_with_outcomes": 1,
        "destinations": [
            {"tracker": "simkl", "scope": "household", "outcomes": {"success": 1}},
            {"tracker": "trakt", "scope": "primary", "outcomes": {"failed": 1}},
        ],
        "recent_outcomes": [
            {
                "correlation_id": "a" * 24,
                "operation": "media.scrobble",
                "tracker": "simkl",
                "scope": "household",
                "outcome": "success",
                "category": "delivered",
                "http_status": 200,
                "classified_retryable": False,
                "retry_disposition": "none",
            },
            {
                "correlation_id": "a" * 24,
                "operation": "media.scrobble",
                "tracker": "trakt",
                "scope": "primary",
                "outcome": "failed",
                "category": "transient",
                "http_status": 503,
                "classified_retryable": True,
                "retry_disposition": "confirm_history",
            },
        ],
    }
    assert all(
        value not in response.text
        for value in (
            "Private title",
            "Private owner",
            "partner-profile",
            "Incognito title",
            "Incognito owner",
        )
    )


@pytest.mark.asyncio
async def test_diagnostics_bundle_reports_latest_plex_poll_with_no_network_probe(runtime, monkeypatch):
    runtime.settings_mgr.set_server_enabled("plex", True)
    monkeypatch.setattr(runtime, "is_admin_request", lambda _request: True)
    plex = runtime.reverse_sync_mgr.plex
    monkeypatch.setattr(plex, "base_url", "https://plex.example.test")
    monkeypatch.setattr(plex, "token", "fixture-plex-token")
    requests: list[str] = []
    response = httpx.Response(401)

    def respond(request):
        requests.append(request.url.path)
        if request.url.path == "/identity":
            return httpx.Response(200, json={"MediaContainer": {"machineIdentifier": "plex-server-uuid-1"}})
        return response

    async with (
        make_async_test_client(runtime.app) as client,
        httpx.AsyncClient(transport=httpx.MockTransport(respond)) as plex_http,
    ):
        monkeypatch.setattr(plex, "_external_client", plex_http)

        async def poll_report():
            before = len(requests)
            bundle = (await client.get("/api/diagnostics/bundle")).json()
            assert len(requests) == before
            return bundle["plex_playback_poll"]

        assert await runtime._refresh_plex_playback()
        assert (await poll_report())["state"] == "idle"
        assert await runtime._refresh_plex_playback(kind="targeted")
        targeted_report = await poll_report()
        assert targeted_report["state"] == "idle"
        assert targeted_report["kind"] == "targeted"
        assert isinstance(targeted_report["elapsed_ms"], int)

        payload = _plex_movie_payload(event="media.play", title="Fixture with missing identity")
        payload["Metadata"].pop("ratingKey")
        runtime.playback_mgr.update_playback(parse_plex_webhook(payload))
        assert await runtime._refresh_plex_playback()
        report = await poll_report()
        assert report["state"] == "waiting_for_identity"
        assert report["outcomes"] == {"missing_identity": 1}
        assert not requests

        runtime.playback_mgr.clear()
        payload = _plex_movie_payload(event="media.play", title="Fixture with exact identity")
        runtime.playback_mgr.update_playback(parse_plex_webhook(payload))
        assert not await runtime._refresh_plex_playback()
        report = await poll_report()
        assert report["state"] == "read_failed"
        assert report["read_failure"] == 401
        assert "last_attempt_at" in report and "last_successful_read_at" not in report

        response = httpx.Response(200, json={"MediaContainer": {"size": 1, "Metadata": {}}})
        assert not await runtime._refresh_plex_playback()
        report = await poll_report()
        assert report["read_failure"] == "invalid_response"

        response = httpx.Response(200, json={"MediaContainer": {"size": 0}})
        assert await runtime._refresh_plex_playback()
        report = await poll_report()
        assert report["state"] == "awaiting_measurement"
        assert report["outcomes"] == {"no_exact_match": 1}
        assert report["last_successful_read_at"] == report["checked_at"]
        assert "last_measurement_at" not in report

        row = {
            "type": "movie",
            "ratingKey": "99001",
            "duration": 9_960_000,
            "viewOffset": 0,
            "User": {"id": 1},
            "Player": {"machineIdentifier": "player-uuid-1", "state": "playing"},
            "Session": {"id": "fixture-private-session"},
        }
        response = httpx.Response(200, json={"MediaContainer": {"size": 1, "Metadata": [row]}})
        assert await runtime._refresh_plex_playback()
        report = await poll_report()
        assert report["state"] == "measured"
        assert report["outcomes"] == {"measured": 1}
        assert report["last_measurement_at"] == report["checked_at"]
        assert not any(
            value in json.dumps(report) for value in ("plex-server-uuid-1", "player-uuid-1", "fixture-private-session")
        )

        runtime.playback_mgr.clear()
        payload = _plex_movie_payload(event="media.play", title="Fixture with filtered poll row")
        runtime.playback_mgr.update_playback(parse_plex_webhook(payload))
        row.pop("Player")
        response = httpx.Response(200, json={"MediaContainer": {"size": 1, "Metadata": [row]}})
        assert await runtime._refresh_plex_playback()
        report = await poll_report()
        assert report["state"] == "awaiting_measurement"
        assert report["outcomes"] == {"no_exact_match": 1, "row_missing_player_id": 1}
        assert "player-uuid-1" not in json.dumps(report)

        runtime.incognito_mgr.activate_pause("global", duration_seconds=1800)
        assert await runtime._refresh_plex_playback()
        assert await poll_report() == {"state": "withheld"}


@pytest.mark.asyncio
async def test_diagnostics_bundle_retains_simkl_rejection_after_queue_cleanup(runtime, monkeypatch):
    runtime.settings_mgr.set_tracker_enabled("simkl", True)
    monkeypatch.setattr(runtime, "is_admin_request", lambda _request: True)
    monkeypatch.setattr(runtime.simkl, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.simkl, "is_enabled", lambda: True)
    monkeypatch.setattr(runtime.simkl, "_clock", lambda: 1_700_000_000.0)
    monkeypatch.setattr(runtime.notifier, "send_failure_alert", AsyncMock())
    paths: list[str] = []

    def respond(request):
        paths.append(request.url.path)
        if request.url.path == "/scrobble/stop":
            return httpx.Response(404, json={"error": "id_err", "detail": "Private fixture title"})
        assert request.url.path == "/sync/history"
        return httpx.Response(200, json={"added": {"episodes": 1}})

    media = ParsedMedia(
        event="media.pause",
        username="viewer",
        media_type="episode",
        title="Private fixture title",
        season=1,
        episode=2,
        progress=89.0,
    )
    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(respond)) as simkl_http,
        make_async_test_client(runtime.app) as client,
    ):
        monkeypatch.setattr(runtime.simkl, "get_client", lambda: simkl_http)
        result = await runtime.execute_simkl_scrobble(media, "scrobble_stop", "media.pause")
        assert result["status"] == "failed"
        repair_rows = runtime.queue_mgr.list_inspectable_items("repair_required", limit=10, offset=0)
        assert len(repair_rows) == 1
        assert repair_rows[0]["event_type"] == "simkl_scrobble_stop"

        # A separately requested history operation can have a different provider outcome.
        history = media.model_copy(update={"event": "media.scrobble"})
        result = await runtime.execute_simkl_scrobble(history, "mark_watched", "media.scrobble")
        assert result["status"] == "success"

        bundle = await client.get("/api/diagnostics/bundle")
        report = bundle.json()["simkl_delivery"]
        assert report["destination_scope"] == "primary"
        assert [
            (entry["operation"], entry["state"], entry["reason"], entry["http_status"]) for entry in report["outcomes"]
        ] == [
            ("scrobble_stop", "rejected", "id_err", 404),
            ("history_add", "http_2xx", None, 200),
        ]
        assert "Private fixture title" not in bundle.text
        assert paths == ["/scrobble/stop", "/sync/history"]

        runtime.incognito_mgr.activate_pause("global", duration_seconds=1800)
        monkeypatch.setattr(runtime.simkl, "_clock", time.time)
        await runtime.simkl.sync_history(history)
        assert len(runtime.simkl.get_delivery_observations()) == 3
        filtered_report = (await client.get("/api/diagnostics/bundle")).json()["simkl_delivery"]
        assert filtered_report == report


@pytest.mark.asyncio
async def test_diagnostics_bundle_scrubs_secrets_urls_ips_usernames_and_queue_payloads(runtime):
    client = make_async_test_client(runtime.app)
    secret_token = "webhook-secret-fixture"
    trakt_access = "trakt-access-fixture"
    trakt_client_secret = "trakt-runtime-secret-fixture"
    pushover_user = "pushover-user-key-fixture"
    letterboxd_user = "letterboxd_private_viewer"
    private_host = "plex.my-homelab-secret.internal"
    private_ip = "192.168.42.77"
    private_ipv6 = "2001:db8:85a3::8a2e:370:7334"
    private_user = "alice_private_viewer"
    partner_user = "bob_secret_partner"
    extra_partner = "charlie_file_partner"
    extra_partner_token = "charlie-partner-oauth-fixture"
    private_library = "Private Family Vault"

    runtime.trakt.access_token = trakt_access
    runtime.settings_mgr.update_all_settings(
        {
            "arr": {"sonarr_url": f"http://{private_host}:8989", "sonarr_api_key": "sonarr-api-fixture"},
            "notifications": {
                "discord_webhook_url": "https://discord.com/api/webhooks/123456/discord-webhook-fixture",
                "telegram_bot_token": "telegram-bot-fixture",
                "pushover_user_key": pushover_user,
            },
            "credentials": {
                "trakt": {"client_id": "trakt-cid-fixture", "client_secret": trakt_client_secret},
                "letterboxd": {"username": letterboxd_user},
            },
            "rules": {"ignore_libraries": [private_library]},
        }
    )
    # Write a real partner token file under data/tokens/<partner>_tokens.json without calling get_client()
    runtime.user_mgr.tokens_dir.mkdir(parents=True, exist_ok=True)
    runtime.user_mgr.crypto.write_secure_json(
        runtime.user_mgr.tokens_dir / f"{extra_partner}_tokens.json",
        {
            "access_token": extra_partner_token,
            "created_at": int(time.time()),
            "expires_in": 30 * 86400,
        },
    )
    runtime.queue_mgr.enqueue(
        "sync_collection",
        {"movies": [{"title": "Private Queue Movie Title", "ids": {"imdb": "tt1234567"}}]},
        error=(
            f"Upstream failed syncing Private Queue Movie Title via http://{private_ip}:32400 "
            f"with Bearer {trakt_access} for {private_user} (sonarr-api-fixture)"
        ),
        username=private_user,
        status="failed",
    )

    with runtime.log_mgr.capture_context():
        logging.getLogger("omniscrobble.test").warning(
            "[16:34:10] Diagnostic log test host=%s url=https://%s:8443/hook?token=%s ip=%s ipv6=%s "
            "mapped=[::ffff:192.168.1.1]:8080 scoped=fe80::1%%eth0 prefixed=ip:%s "
            "user=%s partner=%s file=data/tokens/%s_tokens.json lib=%s creds=%s/%s/%s/%s/%s/%s encoded=%s",
            private_host,
            private_host,
            secret_token,
            private_ip,
            private_ipv6,
            private_ipv6,
            private_user,
            partner_user,
            extra_partner,
            private_library,
            trakt_client_secret,
            pushover_user,
            letterboxd_user,
            "telegram-bot-fixture",
            "discord-webhook-fixture",
            extra_partner_token,
            quote(trakt_client_secret, safe=""),
        )

    with (
        patch.object(runtime.Config, "WEBHOOK_SECRET", secret_token),
        patch.object(runtime.Config, "EXTERNAL_URL", f"https://{private_host}:8443"),
        patch.object(runtime.Config, "PLEX_ALLOWED_USERS", [private_user]),
        patch.object(runtime.Config, "CO_WATCH_USER", partner_user),
    ):
        resp = await client.get(f"/api/diagnostics/bundle?token={secret_token}")
        assert resp.status_code == 200
        bundle = resp.json()

    serialized = json.dumps(bundle)
    for forbidden in (
        secret_token,
        trakt_access,
        trakt_client_secret,
        pushover_user,
        letterboxd_user,
        "sonarr-api-fixture",
        "discord-webhook-fixture",
        "telegram-bot-fixture",
        extra_partner_token,
        private_host,
        private_ip,
        private_ipv6,
        ":8080",
        "%eth0",
        private_user,
        partner_user,
        extra_partner,
        private_library,
        "Private Queue Movie Title",
        "http://",
        "https://",
    ):
        assert forbidden not in serialized, f"Leaked forbidden string in diagnostic bundle: {forbidden}"

    assert bundle["offline_queue"]["counts_by_status"]["failed"] >= 1
    assert bundle["offline_queue"]["counts_by_event_type"]["sync_collection"]["failed"] >= 1
    assert bundle["offline_queue"]["recent_errors"]
    first_err = bundle["offline_queue"]["recent_errors"][0]["last_error"]
    assert "[redacted-title]" in first_err
    assert "[redacted-url]" in first_err
    assert "[redacted-user]" in first_err
    assert bundle["token_health"]["partners"]["configured_count"] >= 2
    assert bundle["token_health"]["partners"]["authenticated_count"] >= 1
    assert any("[16:34:10]" in line for line in bundle["logs"]["lines"])
    assert "reauth_url" not in serialized


@pytest.mark.asyncio
async def test_diagnostics_bundle_filters_incognito_logs_and_queue_errors(runtime):
    client = make_async_test_client(runtime.app)

    # Emit a normal log timestamped 2 minutes before the Incognito pause starts
    prior_ts = datetime.fromtimestamp(time.time() - 120, timezone.utc).isoformat()
    runtime.log_mgr.handler.buffer.append(
        {
            "timestamp": prior_ts,
            "level": "INFO",
            "name": "omniscrobble.test",
            "message": "Normal startup diagnostic line",
            "line": f"{prior_ts} [INFO] omniscrobble.test: Normal startup diagnostic line",
            "raw": f"{prior_ts} [INFO] omniscrobble.test: Normal startup diagnostic line",
        }
    )

    # Activate global Incognito pause and emit a log + viewing queue error during the paused window
    runtime.incognito_mgr.activate_pause("global", duration_seconds=1800)
    with runtime.log_mgr.capture_context():
        logging.getLogger("omniscrobble.test").info("Paused viewing Secret Incognito Film")

    paused_media = ParsedMedia(
        event="media.scrobble",
        media_type="movie",
        title="Secret Incognito Film",
        year=2025,
        progress=100.0,
        username="alice",
        server_type="plex",
        server_id="plex-server-uuid-1",
        ids={"imdb": "tt9999999"},
    )
    runtime.queue_mgr.enqueue(
        "sync_history",
        paused_media.to_trakt_history_payload(),
        error="Temporary failure while syncing Secret Incognito Film",
        username="alice",
        status="failed",
        eligibility_media=paused_media,
        source_service="plex",
    )

    with patch.object(runtime, "is_admin_request", return_value=True):
        resp = await client.get("/api/diagnostics/bundle")
        assert resp.status_code == 200
        bundle = resp.json()

    serialized = json.dumps(bundle)
    assert "Secret Incognito Film" not in serialized
    assert bundle["schema_versions"]["incognito_db"]["global_pause_active"] is True
    assert not any(
        "Secret Incognito Film" in item.get("last_error", "") for item in bundle["offline_queue"]["recent_errors"]
    )
    assert any("Normal startup diagnostic line" in line for line in bundle["logs"]["lines"])


@pytest.mark.asyncio
async def test_decision_trace_attached_for_below_threshold_stop_and_async_delivery(runtime):
    client = make_async_test_client(runtime.app)
    runtime.settings_mgr.update_all_settings(
        {
            "servers": {"plex": True},
            "rules": {"movie_scrobble_threshold": 90.0, "scrobble_threshold": 80.0, "min_duration_seconds": 0},
        }
    )

    with (
        patch.object(runtime.Config, "WEBHOOK_SECRET", "trace_secret"),
        patch.object(runtime.Config, "PLEX_ALLOWED_USERS", ["alice"]),
        patch.object(runtime.trakt, "is_authenticated", return_value=True),
        patch.object(runtime.trakt, "scrobble_stop", new=AsyncMock(return_value={"status": "ok"})),
        patch.object(runtime.trakt, "sync_history", new=AsyncMock(return_value={"status": "ok"})),
        patch.object(runtime, "execute_multi_tracker_dispatch", new=AsyncMock(return_value=None)),
    ):
        # 1. Stop below 90.0% movie threshold -> threshold gate should show "skip"
        stop_payload = _plex_movie_payload(event="media.stop", progress=64.2)
        resp = await client.post("/webhook?token=trace_secret", json=stop_payload)
        assert resp.status_code == 200

        events_resp = await client.get("/api/events?token=trace_secret")
        assert events_resp.status_code == 200
        stop_event = events_resp.json()["events"][0]
        trace = stop_event["decision_trace"]
        gates = {step["gate"]: step for step in trace}
        assert [step["gate"] for step in trace] == [
            "auth",
            "server_enabled",
            "user_allowed",
            "media_filter",
            "incognito",
            "progress",
            "automation_rule",
            "threshold",
            "delivery",
        ]
        assert gates["server_enabled"] == {"gate": "server_enabled", "status": "pass", "detail": "plex"}
        assert gates["progress"]["source"] == "webhook"
        assert gates["progress"]["reason_code"] == "measured_progress"
        assert float(gates["progress"]["incoming_percent"]) == pytest.approx(64.2)
        assert gates["progress"]["accepted_percent"] == gates["progress"]["incoming_percent"]
        assert gates["threshold"]["status"] == "skip"
        assert "64.2% < 90.0% movie threshold" in gates["threshold"]["detail"]

        # Webhook Inspector should carry the exact same trace
        debug_resp = await client.get("/api/debug/webhooks?token=trace_secret")
        assert debug_resp.status_code == 200
        debug_entry = debug_resp.json()["webhooks"][0]
        assert debug_entry["decision_trace"] == trace

        # Non-admin public /api/events must omit internal decision_trace
        public_resp = await client.get("/api/events")
        assert public_resp.status_code == 200
        assert "decision_trace" not in public_resp.json()["events"][0]

        # 2. Completed scrobble + async multi-tracker update updates delivery gate in trace
        scrobble_payload = _plex_movie_payload(
            event="media.scrobble", title="Arrival", year=2016, progress=100.0, rating_key="99002", imdb_id="tt2543164"
        )
        scrobble_resp = await client.post("/webhook?token=trace_secret", json=scrobble_payload)
        assert scrobble_resp.status_code == 200
        scrobble_event = (await client.get("/api/events?token=trace_secret")).json()["events"][0]
        event_id = scrobble_event["event_id"]

        runtime.update_event_tracker_delivery(event_id, {"simkl": "queued"}, {"simkl": {"error": "HTTP 503"}})
        updated_event = (await client.get("/api/events?token=trace_secret")).json()["events"][0]
        delivery_step = next(step for step in updated_event["decision_trace"] if step["gate"] == "delivery")
        assert delivery_step["status"] == "hold"
        assert "trakt: ok" in delivery_step["detail"]
        assert "simkl: queued" in delivery_step["detail"]


@pytest.mark.asyncio
async def test_decision_trace_never_leaks_incognito_or_filtered_viewings(runtime):
    client = make_async_test_client(runtime.app)
    runtime.settings_mgr.update_all_settings(
        {
            "servers": {"plex": True},
            "rules": {"ignore_libraries": ["Private Vault"], "min_duration_seconds": 0},
        }
    )

    with (
        patch.object(runtime.Config, "WEBHOOK_SECRET", "privacy_secret"),
        patch.object(runtime.Config, "PLEX_ALLOWED_USERS", ["alice"]),
        patch.object(runtime.trakt, "is_authenticated", return_value=True),
    ):
        # 1. Blocked by media filter (excluded library) -> must drop silently with zero trace
        filtered_payload = _plex_movie_payload(
            event="media.scrobble", title="Hidden Library Movie", library="Private Vault", progress=100.0
        )
        resp = await client.post("/webhook?token=privacy_secret", json=filtered_payload)
        assert resp.status_code == 200
        assert resp.json() == {"status": "ignored", "reason": "Observation excluded by policy."}
        assert (await client.get("/api/events?token=privacy_secret")).json()["events"] == []
        assert (await client.get("/api/debug/webhooks?token=privacy_secret")).json()["webhooks"] == []

        # 2. Blocked by Incognito global pause -> must drop silently with zero trace
        runtime.incognito_mgr.activate_pause("global", duration_seconds=1800)
        private_payload = _plex_movie_payload(
            event="media.scrobble", title="Private Incognito Movie", library="Movies", progress=100.0
        )
        resp = await client.post("/webhook?token=privacy_secret", json=private_payload)
        assert resp.status_code == 200
        assert resp.json() == {"status": "ignored", "reason": "Observation excluded by policy."}
        assert (await client.get("/api/events?token=privacy_secret")).json()["events"] == []
        assert (await client.get("/api/debug/webhooks?token=privacy_secret")).json()["webhooks"] == []


@pytest.mark.asyncio
async def test_decision_trace_records_automation_rule_suppress_and_loop_prevention(runtime):
    client = make_async_test_client(runtime.app)
    runtime.settings_mgr.update_all_settings({"servers": {"plex": True}, "rules": {"min_duration_seconds": 0}})
    runtime.automation_rules_mgr.replace_rules(
        [
            {
                "id": "suppress-test",
                "name": "Skip Living Room",
                "enabled": True,
                "action": "suppress",
                "conditions": {"media_types": ["movie"]},
            }
        ]
    )

    with (
        patch.object(runtime.Config, "WEBHOOK_SECRET", "rule_secret"),
        patch.object(runtime.Config, "PLEX_ALLOWED_USERS", ["alice"]),
        patch.object(runtime.trakt, "is_authenticated", return_value=True),
    ):
        payload = _plex_movie_payload(event="media.scrobble", progress=100.0)
        resp = await client.post("/webhook?token=rule_secret", json=payload)
        assert resp.status_code == 200
        assert resp.json()["status"] == "ignored"

        ev = (await client.get("/api/events?token=rule_secret")).json()["events"][0]
        gates = {step["gate"]: step for step in ev["decision_trace"]}
        assert gates["automation_rule"]["status"] == "skip"
        assert gates["delivery"]["status"] == "skip"

        # Loop prevention suppression records loop_prevention: skip on Webhook Inspector
        runtime.loop_prevention.ignore("99001")
        loop_resp = await client.post("/webhook?token=rule_secret", json=payload)
        assert loop_resp.status_code == 200
        assert loop_resp.json()["reason"] == "loop_prevention"
        wh = (await client.get("/api/debug/webhooks?token=rule_secret")).json()["webhooks"][0]
        assert any(step["gate"] == "loop_prevention" and step["status"] == "skip" for step in wh["decision_trace"])


@pytest.mark.asyncio
async def test_diagnostics_bundle_withholds_incognito_worker_errors_and_handles_corrupt_stores(runtime):
    client = make_async_test_client(runtime.app)

    # Record a background worker & dispatch error inside an active Incognito pause
    runtime.incognito_mgr.activate_pause("global", duration_seconds=1800)
    paused_iso = datetime.now(timezone.utc).isoformat()
    runtime.application_services.worker_status["queue"] = {
        "status": "failed",
        "last_restart_at": paused_iso,
        "last_error": "Worker crashed on Confidential Paused Movie",
    }
    runtime.application_services.dispatch_status.update(
        {
            "failed": 1,
            "last_failure": "Dispatch failed for Confidential Paused Movie",
            "last_failure_at": paused_iso,
        }
    )

    # Legacy viewing queue item without ELIGIBILITY_MEDIA_KEY must fail closed
    runtime.queue_mgr.enqueue(
        "sync_history",
        {"movies": [{"title": "Legacy Unverified Movie"}]},
        error="Legacy viewing failure",
        username="alice",
        status="failed",
    )

    with patch.object(runtime, "is_admin_request", return_value=True):
        resp = await client.get("/api/diagnostics/bundle")
        assert resp.status_code == 200
        bundle = resp.json()

    serialized = json.dumps(bundle)
    assert "Confidential Paused Movie" not in serialized
    assert "Legacy Unverified Movie" not in serialized
    assert "Legacy viewing failure" not in serialized
    assert "[redacted-by-privacy-policy]" in serialized

    # Verify runtime future-schema queue.db and future-schema / 0-byte incognito.db degrade cleanly
    with closing(sqlite3.connect(runtime.queue_mgr.db_path)) as conn:
        conn.execute("PRAGMA user_version = 99")
        conn.commit()
    with closing(sqlite3.connect(runtime.incognito_mgr.store.db_path)) as conn:
        conn.execute("PRAGMA user_version = 99")
        conn.commit()
    runtime.incognito_mgr.store._future_schema_version = 99

    with patch.object(runtime, "is_admin_request", return_value=True):
        future_resp = await client.get("/api/diagnostics/bundle")
        assert future_resp.status_code == 200
        future_bundle = future_resp.json()
    assert future_bundle["offline_queue"]["status"] == "unsupported"
    assert future_bundle["schema_versions"]["incognito_db"]["status"] == "unsupported"
    assert future_bundle["schema_versions"]["incognito_db"]["observed_version"] == 99

    runtime.incognito_mgr.store._future_schema_version = None
    runtime.incognito_mgr.store.db_path.write_bytes(b"")
    with patch.object(runtime, "is_admin_request", return_value=True):
        degraded = await client.get("/api/diagnostics/bundle")
        assert degraded.status_code == 200
        degraded_bundle = degraded.json()
    assert degraded_bundle["schema_versions"]["incognito_db"]["status"] == "unavailable"


@pytest.mark.asyncio
async def test_member_events_project_decision_trace_and_incognito_beats_loop_prevention(runtime):
    client = make_async_test_client(runtime.app)
    media = ParsedMedia(
        event="media.scrobble",
        media_type="movie",
        title="Arrival",
        year=2016,
        progress=100.0,
        username="member_alice",
        server_type="plex",
        rating_key="77001",
        ids={"imdb": "tt2543164"},
    )
    event_id = runtime.log_event(
        media,
        "mark_watched",
        {"status": "ok"},
        decision_trace=[
            {"gate": "auth", "status": "pass"},
            {"gate": "progress", "status": "pass", "detail": "previous 20.0%", "previous_percent": "20.0"},
            {"gate": "media_filter", "status": "skip", "detail": "Path matched /mnt/private/.*"},
            {"gate": "delivery", "status": "pass", "detail": "trakt: ok, household: failed, media_servers: ok"},
        ],
    )
    runtime.update_event_tracker_delivery(
        event_id, {"trakt": "success", "household": "failed", "media_servers": "success"}
    )

    member_principal = DashboardPrincipal(
        username="member_alice",
        role="member",
        source="session",
    )
    with patch.object(runtime, "get_dashboard_principal", return_value=member_principal):
        member_resp = await client.get("/api/events")
        assert member_resp.status_code == 200
        member_ev = member_resp.json()["events"][0]
        trace_by_gate = {step["gate"]: step for step in member_ev["decision_trace"]}
        assert "progress" not in trace_by_gate
        assert trace_by_gate["media_filter"]["detail"] == "Excluded by media filter"
        assert "household" not in trace_by_gate["delivery"].get("detail", "")
        assert "media_servers" not in trace_by_gate["delivery"].get("detail", "")
        assert "trakt: ok" in trace_by_gate["delivery"].get("detail", "")

        # Member principal preserves explicit pending_review hold status in trace
        runtime.log_event(
            media,
            "pending_review",
            {"status": "pending_review", "reason": "Held by rule"},
            decision_trace=[
                {"gate": "automation_rule", "status": "hold", "detail": "Held by rule"},
                {"gate": "delivery", "status": "hold", "detail": "Held by rule"},
            ],
        )
        hold_ev = (await client.get("/api/events")).json()["events"][0]
        hold_delivery = next(step for step in hold_ev["decision_trace"] if step["gate"] == "delivery")
        assert hold_delivery["status"] == "hold"

        # Member principal must be rejected from GET /api/diagnostics/bundle
        with patch.object(runtime.Config, "WEBHOOK_SECRET", "admin-only-secret"):
            bundle_resp = await client.get("/api/diagnostics/bundle")
            assert bundle_resp.status_code == 401

    # HTTP webhook ingestion: Incognito admission MUST drop silently before loop_prevention or capture
    runtime.settings_mgr.update_all_settings({"servers": {"plex": True}, "rules": {"min_duration_seconds": 0}})
    runtime.incognito_mgr.activate_pause("global", duration_seconds=1800)
    runtime.loop_prevention.ignore("77001")
    with (
        patch.object(runtime.Config, "WEBHOOK_SECRET", "incognito-loop-secret"),
        patch.object(runtime.Config, "PLEX_ALLOWED_USERS", ["member_alice"]),
    ):
        webhook_resp = await client.post(
            "/webhook?token=incognito-loop-secret",
            json=_plex_movie_payload(
                event="media.scrobble",
                title="Arrival",
                year=2016,
                progress=100.0,
                user="member_alice",
                rating_key="77001",
            ),
        )
    assert webhook_resp.status_code == 200
    assert webhook_resp.json() == {"status": "ignored", "reason": "Observation excluded by policy."}
    assert runtime.webhook_debugger.get_history(limit=10) == []


@pytest.mark.asyncio
async def test_sonarr_permanent_error_and_automation_route_trace_accuracy(runtime):
    client = make_async_test_client(runtime.app)
    runtime.settings_mgr.update_all_settings({"servers": {"plex": True}, "rules": {"min_duration_seconds": 0}})

    # 1. Sonarr permanent Trakt 401 error must record delivery: fail (not pass)
    sonarr_payload = {
        "eventType": "Download",
        "series": {"title": "Severance", "tvdbId": 371980, "imdbId": "tt11280740"},
        "episodes": [{"seasonNumber": 1, "episodeNumber": 1, "title": "Good News About Hell"}],
    }
    with (
        patch.object(runtime.Config, "WEBHOOK_SECRET", "arr_secret"),
        patch.object(runtime.Config, "SYNC_COLLECTION", True),
        patch.object(
            runtime.trakt, "sync_collection", new=AsyncMock(return_value={"status": "error", "error": "HTTP 401"})
        ),
    ):
        resp = await client.post("/sonarr?token=arr_secret", json=sonarr_payload)
        assert resp.status_code == 200
        wh = (await client.get("/api/debug/webhooks?token=arr_secret")).json()["webhooks"][0]
        delivery = next(step for step in wh["decision_trace"] if step["gate"] == "delivery")
        assert delivery["status"] == "fail"
        assert "trakt: failed" in delivery["detail"]

    # 2. Automation route under SCROBBLE_MODE=watched_only still dispatches stop -> threshold pass, not skip
    runtime.automation_rules_mgr.replace_rules(
        [
            {
                "id": "route-movies",
                "name": "Route Movies",
                "enabled": True,
                "action": "route",
                "conditions": {"media_types": ["movie"]},
                "trackers": ["trakt"],
            }
        ]
    )
    with (
        patch.object(runtime.Config, "WEBHOOK_SECRET", "arr_secret"),
        patch.object(runtime.Config, "SCROBBLE_MODE", "watched_only"),
        patch.object(runtime.Config, "PLEX_ALLOWED_USERS", ["alice"]),
        patch.object(runtime.trakt, "is_authenticated", return_value=True),
        patch.object(
            runtime.multi_tracker,
            "dispatch_scrobble",
            new=AsyncMock(return_value={"status": "success", "trackers": ["trakt"], "trakt": {"status": "ok"}}),
        ),
    ):
        stop_payload = _plex_movie_payload(event="media.stop", progress=95.0, rating_key="88001")
        resp = await client.post("/webhook?token=arr_secret", json=stop_payload)
        assert resp.status_code == 200
        ev = (await client.get("/api/events?token=arr_secret")).json()["events"][0]
        gates = {step["gate"]: step for step in ev["decision_trace"]}
        assert gates["threshold"]["status"] == "pass"
        assert "95.0%" in gates["threshold"]["detail"]

    # 3. Replay endpoint sanitizes bare Bearer tokens in BOTH result.error and decision_trace
    replay_body = {
        "source": "plex",
        "payload": _plex_movie_payload(event="media.stop", progress=95.0, rating_key="88002"),
        "dispatch": True,
    }
    with (
        patch.object(runtime.Config, "WEBHOOK_SECRET", "arr_secret"),
        patch.object(runtime.Config, "PLEX_ALLOWED_USERS", ["alice"]),
        patch.object(runtime.trakt, "is_authenticated", return_value=True),
        patch.object(
            runtime.trakt,
            "scrobble_stop",
            new=AsyncMock(side_effect=RuntimeError("Upstream Bearer leaked_tok_xyz failed")),
        ),
    ):
        runtime.automation_rules_mgr.replace_rules([])
        replay_resp = await client.post("/api/debug/replay?token=arr_secret", json=replay_body)
        assert replay_resp.status_code == 200
        replay_data = replay_resp.json()
        assert "leaked_tok_xyz" not in json.dumps(replay_data)
        assert "●●●●●●●●" in replay_data["result"]["error"]
        delivery_step = next(step for step in replay_data["decision_trace"] if step["gate"] == "delivery")
        assert delivery_step["status"] == "fail"
        assert "●●●●●●●●" in delivery_step["detail"]
