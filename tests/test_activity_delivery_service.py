"""Unit tests for explicitly injected activity delivery state and collaborators."""

import json
from unittest.mock import MagicMock

import pytest

from app.plex_parser import ParsedMedia
from app.services.activity_delivery import ActivityDeliveryManager
from app.services.queue_manager import QueueManager
from tests.helpers import make_async_test_client


def test_activity_delivery_manager_updates_injected_event_store():
    event = {"event_id": "event-1", "action": "mark_watched"}
    saved = []

    class LogManager:
        @staticmethod
        def sanitize_line(line):
            return f"safe:{line}"

    delivery = ActivityDeliveryManager(
        events=[event],
        save_events=lambda: saved.append(True),
        queue=object(),
        log_manager=LogManager(),
        notifier=object(),
    )

    delivery.update_event_tracker_delivery(
        "event-1",
        {"trakt": "success", "simkl": "failed"},
        {"simkl": {"status": 503, "error": "temporary upstream failure"}},
    )

    assert event["tracker_delivery"] == {"trakt": "success", "simkl": "failed"}
    assert event["delivery_status"] == "partial"
    assert event["tracker_delivery_details"]["simkl"]["reason"] == "safe:temporary upstream failure"
    assert event["tracker_delivery_details"]["simkl"]["http_status"] == 503
    assert event["tracker_delivery_details"]["simkl"]["retryable"] is True
    assert event["tracker_delivery_details"]["simkl"]["retry_disposition"] == "confirm_history"
    assert event["tracker_delivery_details"]["simkl"]["history"][-1]["http_status"] == 503
    assert saved == [True]


def test_initial_delivery_details_apply_history_retry_policy(runtime):
    details = runtime._initial_delivery_details(
        {"trakt": {"status": 503}},
        {"trakt": "failed"},
        action="mark_watched",
    )
    assert details["trakt"]["http_status"] == 503
    assert details["trakt"]["retryable"] is True
    assert details["trakt"]["retry_disposition"] == "confirm_history"


@pytest.mark.asyncio
async def test_activity_masks_provider_credentials_before_storage_and_after_reload(runtime, monkeypatch):
    secret = "test-activity-credential"
    monkeypatch.setattr(runtime.config, "WEBHOOK_SECRET", secret)
    media = ParsedMedia(event="media.scrobble", username="viewer", media_type="movie", title="The Bearer of Bad News")
    error = f"HTTP 503: /webhook?token=fixture-query&source=plex with Bearer fixture+bearer/= on {secret}"
    expected_error = "HTTP 503: /webhook?token=●●●●●●●●&source=plex with Bearer ●●●●●●●● on ●●●●●●●●"
    result = {"status": "error", "error": error, "provider": {"access_token": "fixture-structured"}}

    event_id = runtime.log_event(media, "mark_watched", result, cowatch_status={"scheduled": True})
    runtime.update_event_cowatch_status(event_id, "failed", error)
    record = json.loads(runtime.EVENTS_FILE.read_text(encoding="utf-8"))[0]
    assert result["error"] == error
    assert record["raw_result"]["error"] == expected_error
    assert record["raw_result"]["provider"]["access_token"] == "[REDACTED]"
    assert record["cowatch_status"]["reason"] == expected_error

    # Older activity files may have stored the original provider text.
    record["raw_result"] = result
    record["cowatch_status"]["reason"] = error
    record["tracker_delivery_details"]["household"]["history"][0]["reason"] = error
    runtime.EVENTS_FILE.write_text(json.dumps([record]), encoding="utf-8")
    runtime.reload_recent_events_in_place()

    async with make_async_test_client(runtime.app) as client:
        client.cookies.set("admin_token", secret)
        response = await client.get("/api/events")
    assert response.status_code == 200
    event = response.json()["events"][0]
    assert event["event_id"] == event_id
    assert event["media_payload"]["title"] == media.title
    assert event["cowatch_status"]["reason"] == expected_error
    assert event["tracker_delivery_details"]["household"]["history"][0]["reason"] == expected_error
    assert event["raw_result"]["error"] == expected_error
    assert event["raw_result"]["provider"]["access_token"] == "[REDACTED]"


def test_household_queue_mapping_survives_reload_and_keeps_owner_outcome_separate(tmp_path):
    queue = QueueManager(tmp_path / "destinations.db")
    event = {"event_id": "shared-event", "tracker_delivery": {"trakt": "queued"}}
    log = MagicMock()
    log.sanitize_line.side_effect = lambda text: text
    notifier = MagicMock()
    notifier._profile_subscribed.return_value = False
    manager = ActivityDeliveryManager(
        events=[event], save_events=MagicMock(), queue=queue, log_manager=log, notifier=notifier
    )
    owner_id = queue.enqueue("sync_history", {}, event_id="shared-event")
    partner_id = queue.enqueue("sync_history", {}, event_id="shared-event", username="partner")
    manager.register_cowatch_queue("shared-event", partner_id, "partner:trakt")
    manager.record_queue_delivery("shared-event", "sync_history", partner_id, "queued", "HTTP 429", 1)
    partner_detail = next(
        detail
        for destination, detail in event["tracker_delivery_details"].items()
        if destination.startswith("Household · Trakt")
    )
    assert partner_detail["http_status"] == 429 and partner_detail["retryable"] is True
    assert partner_detail["retry_disposition"] == "automatic"

    # Reconstruct persisted activity state as it would be loaded after restart.
    event = json.loads(json.dumps(event))
    manager.events = [event]
    partner_detail = next(
        detail
        for destination, detail in event["tracker_delivery_details"].items()
        if destination.startswith("Household · Trakt")
    )
    queue.mark_failure(partner_id, "Outcome uncertain", max_retries=1)
    manager.record_queue_delivery("shared-event", "sync_history", partner_id, "failed", "Outcome uncertain", 2)
    assert partner_detail["http_status"] is None and partner_detail["retryable"] is False
    assert partner_detail["retry_disposition"] == "confirm_history"
    queue.mark_success(owner_id)
    manager.record_queue_delivery("shared-event", "sync_history", owner_id, "success", "", 2)
    assert event["tracker_delivery"]["trakt"] == "success"
    assert event["tracker_delivery"]["household"] == "failed"
    assert event["cowatch_status"]["synced"] is False
    assert event["delivery_status"] == "partial"
