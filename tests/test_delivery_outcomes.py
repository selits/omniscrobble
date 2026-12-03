"""Shared semantics keep public badges stable and history recovery explicit."""

from dataclasses import FrozenInstanceError
from itertools import product
from unittest.mock import MagicMock

import pytest

from app.services.activity_delivery import ActivityDeliveryManager
from app.services.result_normalizer import (
    DeliveryState,
    RetryDisposition,
    aggregate_delivery_states,
    delivery_outcome,
    normalize_result,
    recorded_outcome,
)


@pytest.mark.parametrize(
    "response,state,category,retry,code",
    [
        ({"status": "success"}, "success", "delivered", "none", None),
        (409, "success", "delivered", "none", 409),
        ({"status": "error", "code": 409}, "success", "already_delivered", "none", 409),
        ({"status": "ignored"}, "skipped", "intentional_skip", "none", None),
        ({"status": "unsupported"}, "unsupported", "unsupported", "none", None),
        ({"queued": True, "status": 503}, "retry_pending", "queued", "none", None),
        ({"status": 401}, "failed", "authorization_or_configuration", "none", 401),
        ({"status": 404}, "failed", "permanent", "none", 404),
        ({"status": 429}, "failed", "transient", "automatic", 429),
        ({"status": 503}, "uncertain", "transient", "confirm_history", 503),
        ({"status": "error", "error": "network timeout"}, "uncertain", "transient", "confirm_history", None),
        ({"status": "error"}, "uncertain", "unknown_failure", "confirm_history", None),
        ({"trakt": {"code": 502}}, "uncertain", "transient", "confirm_history", 502),
    ],
)
def test_history_outcome_preserves_normalization_and_public_mapping(response, state, category, retry, code):
    normalized = normalize_result(response)
    outcome = delivery_outcome(response, duplicate_sensitive=True)
    assert outcome.state == state
    assert outcome.category == category and outcome.status_code == code
    assert outcome.retry == retry
    assert outcome.legacy_state == normalized.state
    assert outcome.queue_status == ("pending" if retry == "automatic" else "failed")


@pytest.mark.parametrize("response", [503, {"error": "network timeout"}, {"status": "error", "code": 429}])
def test_idempotent_updates_can_retry_transient_failure(response):
    outcome = delivery_outcome(response)
    assert outcome.state == DeliveryState.FAILED
    assert outcome.retry == RetryDisposition.AUTOMATIC
    assert outcome.queue_status == "pending"


@pytest.mark.parametrize("history", [True, False])
def test_interrupted_delivery_uses_operation_specific_retry_policy(history):
    outcome = delivery_outcome(duplicate_sensitive=history, interrupted=True)
    assert outcome.legacy_state == "failed"
    assert outcome.state == (DeliveryState.UNCERTAIN if history else DeliveryState.FAILED)
    assert outcome.retry == (RetryDisposition.CONFIRM_HISTORY if history else RetryDisposition.AUTOMATIC)


def test_outcome_is_immutable_and_does_not_retain_response_text():
    response = {"status": 503, "error": "network timeout with private provider response"}
    outcome = delivery_outcome(response, duplicate_sensitive=True)
    response["status"] = 200
    assert outcome.status_code == 503
    assert "private provider response" not in repr(outcome)
    with pytest.raises(FrozenInstanceError):
        outcome.category = "changed"


@pytest.mark.parametrize(
    "states", list(product(["success", "failed", "partial", "queued", "skipped", "legacy_unknown"], repeat=2))
)
@pytest.mark.parametrize("household", [False, True])
def test_aggregate_preserves_owner_and_household_truth_tables(states, household):
    # Independent characterization of the pre-CQ-020 public truth table.
    failure = "failed" in states or "partial" in states
    success = "success" in states
    queued = "queued" in states
    expected = (
        "partial"
        if failure and (success or queued)
        else "failed"
        if failure
        else "queued"
        if queued
        else "success"
        if success
        else "skipped"
    )
    if household and success and len(set(states) - {"skipped"}) > 1:
        expected = "partial"
    assert aggregate_delivery_states(iter(states), household=household) == expected


def test_empty_aggregate_is_skipped():
    assert aggregate_delivery_states([]) == "skipped"


@pytest.mark.parametrize("state", ["success", "failed", "partial", "queued", "skipped"])
def test_recorded_badges_never_authorize_an_automatic_retry(state):
    outcome = recorded_outcome(state, "unknown")
    assert outcome.legacy_state == state
    assert outcome.retry == RetryDisposition.NONE
    assert outcome.queue_status == "failed"


def test_recorded_special_cases_preserve_badges():
    assert recorded_outcome("future", "unknown") is None
    uncertain = recorded_outcome("failed", "transient", uncertain=True)
    assert uncertain.state == DeliveryState.UNCERTAIN
    assert uncertain.retry == RetryDisposition.CONFIRM_HISTORY
    assert uncertain.legacy_state == "failed"
    unsupported = recorded_outcome("skipped", "unsupported")
    assert unsupported.state == DeliveryState.UNSUPPORTED
    assert unsupported.legacy_state == "skipped"


def test_activity_read_keeps_event_destination_linkage_and_does_not_save():
    event = {
        "event_id": "shared-event",
        "tracker_delivery": {"trakt": "success", "legacy": "failed", "unknown": "future"},
        "tracker_delivery_details": {
            "trakt": {"state": "success", "category": "delivered"},
            "Household · Trakt · queue 1": {
                "state": "failed",
                "category": "transient",
                "reason": "Outcome uncertain after delivery",
            },
            "simkl": {"state": "queued", "category": "queued"},
            "mal": {"state": "skipped", "category": "unsupported"},
            "unknown": {"state": "future"},
        },
    }
    other = {"event_id": "other", "tracker_delivery": {"trakt": "failed"}}
    saved = MagicMock()
    manager = ActivityDeliveryManager(
        events=[event, other], save_events=saved, queue=object(), log_manager=object(), notifier=object()
    )
    outcomes = manager.get_delivery_outcomes("shared-event")
    assert outcomes["trakt"].state == DeliveryState.SUCCESS
    assert outcomes["Household · Trakt · queue 1"].state == DeliveryState.UNCERTAIN
    assert outcomes["simkl"].state == DeliveryState.RETRY_PENDING
    assert outcomes["mal"].state == DeliveryState.UNSUPPORTED
    assert outcomes["legacy"].retry == RetryDisposition.NONE
    assert "unknown" not in outcomes
    assert manager.get_delivery_outcomes("missing") == {}
    assert event["tracker_delivery"]["trakt"] == "success"
    saved.assert_not_called()


@pytest.mark.parametrize("code,expected", [(429, "queued"), (503, "failed"), (401, "failed"), (None, "failed")])
@pytest.mark.asyncio
async def test_household_initial_failure_obeys_shared_retry_policy(runtime, monkeypatch, code, expected):
    from unittest.mock import AsyncMock

    from app.plex_parser import ParsedMedia
    from app.services.queue_manager import process_queue

    event = {"event_id": "household-outcome", "tracker_delivery": {"trakt": "success"}}
    monkeypatch.setattr(runtime.activity_delivery_mgr, "events", [event])
    monkeypatch.setattr(runtime.activity_delivery_mgr, "save_events", MagicMock())
    client = MagicMock()
    client.is_authenticated.return_value = True
    client.sync_history = AsyncMock(return_value={"status": "error", "code": code, "error": "Provider failure"})
    monkeypatch.setattr(runtime.user_mgr, "get_client", lambda user: client)
    monkeypatch.setattr(runtime.user_mgr, "get_tracker_client", lambda user, tracker: None)
    parsed = ParsedMedia(
        event="media.scrobble", media_type="movie", title="Example", username="owner", ids={"imdb": "tt1234567"}
    )
    status = await runtime.execute_cowatch_sync(
        parsed, "mark_watched", ["partner"], ["trakt"], event_id="household-outcome"
    )
    assert status == expected
    item = runtime.queue_mgr.get_item(1)
    assert item["status"] == ("pending" if expected == "queued" else "failed")
    assert item["event_id"] == "household-outcome" and item["username"] == "partner"
    assert item["payload"] == client.sync_history.call_args.args[0]
    assert event["tracker_delivery"]["trakt"] == "success"
    assert event["cowatch_delivery"]["partner:trakt"] == expected
    if expected == "failed":
        await process_queue(client, runtime.queue_mgr, user_mgr=runtime.user_mgr)
        client.sync_history.assert_awaited_once()
        if code != 401:
            assert runtime.queue_mgr.retry_failed_item(1, "household-outcome") == "confirmation_required"


@pytest.mark.parametrize("code", [429, 503])
@pytest.mark.asyncio
async def test_direct_household_manual_sync_keeps_public_response_and_target_but_guards_history(
    runtime, monkeypatch, code
):
    from unittest.mock import AsyncMock

    from app.services.queue_manager import process_queue
    from tests.helpers import make_async_test_client

    monkeypatch.setattr(runtime.config, "WEBHOOK_SECRET", "test-secret")
    client = MagicMock()
    client.is_authenticated.return_value = True
    response = {"status": code, "error": f"HTTP {code}"}
    client.sync_history = AsyncMock(return_value=response)
    monkeypatch.setattr(runtime.user_mgr, "get_client", lambda user: client)
    async with make_async_test_client(runtime.app) as http:
        http.cookies.set("admin_token", "test-secret")
        result = await http.post(
            "/api/cowatch/sync",
            json={"media_type": "movie", "title": "Example", "ids": {"imdb": "tt1234567"}, "target_user": "partner"},
        )
    assert result.status_code == 200
    assert result.json() == {"status": "success", "target_user": "partner", "result": response}
    item = runtime.queue_mgr.get_item(1)
    assert item["username"] == "partner"
    assert item["payload"] == client.sync_history.call_args.args[0]
    assert item["status"] == ("pending" if code == 429 else "failed")
    if code == 503:
        await process_queue(client, runtime.queue_mgr, user_mgr=runtime.user_mgr)
        client.sync_history.assert_awaited_once()


@pytest.mark.parametrize("details,badges", [(None, None), ([], []), ({"malformed": None}, {"trakt": "success"})])
def test_activity_reader_tolerates_missing_legacy_detail_shapes(details, badges):
    event = {"event_id": "legacy", "tracker_delivery_details": details, "tracker_delivery": badges}
    save = MagicMock()
    manager = ActivityDeliveryManager(
        events=[event], save_events=save, queue=object(), log_manager=object(), notifier=object()
    )
    outcomes = manager.get_delivery_outcomes("legacy")
    assert set(outcomes) == ({"trakt"} if isinstance(badges, dict) else set())
    save.assert_not_called()
