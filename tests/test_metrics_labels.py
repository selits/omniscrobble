"""Unit tests for low-cardinality per-tracker and per-server Prometheus labels."""

from __future__ import annotations

from unittest.mock import MagicMock

from app.metrics import MetricsRegistry
from app.services.activity_delivery import ActivityDeliveryManager


def test_metrics_registry_clamps_tracker_and_server_labels() -> None:
    registry = MetricsRegistry()
    registry.record_tracker_dispatch("Trakt", "Episode", "success")
    registry.record_tracker_dispatch("private-user-tracker", "Secret Show", "mystery-status")
    registry.record_webhook_ingestion("Plex", "processed")
    registry.record_webhook_ingestion("my-secret-host.local", "weird_state")

    text = registry.generate_prometheus_text(uptime_seconds=42.5, queue_pending=1, active_streams=2)

    assert 'omniscrobble_tracker_dispatches_total{tracker="trakt",media_type="episode",outcome="success"} 1' in text
    assert 'omniscrobble_tracker_dispatches_total{tracker="other",media_type="unknown",outcome="other"} 1' in text
    assert 'omniscrobble_webhook_ingestions_total{server="plex",outcome="processed"} 1' in text
    assert 'omniscrobble_webhook_ingestions_total{server="other",outcome="other"} 1' in text

    # Ensure zero PII / untrusted values leak into exposition text
    assert "private-user-tracker" not in text
    assert "Secret Show" not in text
    assert "my-secret-host.local" not in text
    assert "weird_state" not in text
    assert "mystery-status" not in text


def test_activity_delivery_records_tracker_dispatch_metric() -> None:
    registry = MetricsRegistry()
    events = [
        {
            "event_id": "evt-metric-1",
            "type": "movie",
            "action": "mark_watched",
            "tracker_delivery": {},
            "tracker_delivery_details": {},
        }
    ]
    mgr = ActivityDeliveryManager(
        events=events,
        save_events=lambda: None,
        queue=MagicMock(),
        log_manager=MagicMock(sanitize_line=lambda s: s),
        notifier=MagicMock(),
        metrics_registry=registry,
    )

    updated = mgr.update_event_tracker_delivery(
        "evt-metric-1",
        {"trakt": "success", "simkl": "queued", "anilist": "failed"},
        results={"trakt": {"status": "ok"}, "simkl": {"status": "queued"}, "anilist": {"error": "timeout"}},
    )
    assert updated is True
    assert registry.tracker_dispatches_total[("trakt", "movie", "success")] == 1
    assert registry.tracker_dispatches_total[("simkl", "movie", "queued")] == 1
    assert registry.tracker_dispatches_total[("anilist", "movie", "failed")] == 1


def test_metrics_registry_preserves_legacy_plex_trakt_metrics() -> None:
    registry = MetricsRegistry()
    registry.record_request("webhook", 200)
    registry.record_scrobble("episode", "success")

    text = registry.generate_prometheus_text(uptime_seconds=10.0)
    assert 'plex_trakt_requests_total{endpoint="webhook",status="200"} 1' in text
    assert 'plex_trakt_scrobbles_total{media_type="episode",status="success"} 1' in text


def test_ingestion_does_not_record_metric_for_incognito_excluded_observation() -> None:
    import asyncio
    from unittest.mock import AsyncMock

    from starlette.requests import Request

    from app.routes.ingestion import IngestionHandlers, StandaloneScrobblePayload
    from app.services.eligibility import OBSERVATION_EXCLUDED_REASON

    registry = MetricsRegistry()
    settings_mgr = MagicMock()
    settings_mgr.get_allowed_users.return_value = ["viewer"]
    settings_mgr.is_server_enabled.return_value = True
    policy = MagicMock()
    policy.admits_observation.return_value = False
    handlers = IngestionHandlers(
        config=MagicMock(WEBHOOK_SECRET=""),
        settings_mgr=settings_mgr,
        metrics_registry=registry,
        webhook_debugger=MagicMock(),
        logger=MagicMock(),
        process_media_event=AsyncMock(return_value={"status": "ignored", "reason": OBSERVATION_EXCLUDED_REASON}),
        observation_policy=policy,
    )
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/scrobble",
        "headers": [],
        "query_string": b"",
    }
    request = Request(scope)
    payload = StandaloneScrobblePayload(title="Private Film", action="play", media_type="movie")

    res = asyncio.run(handlers.standalone_scrobble_endpoint(request, payload))
    assert res["reason"] == OBSERVATION_EXCLUDED_REASON
    assert registry.webhook_ingestions_total == {}
