"""Queue leasing and retry-safety regression tests."""

import asyncio
import json
import sqlite3
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.clients.trakt_client import TraktClient
from app.plex_parser import ParsedMedia
from app.services import queue_manager as queue_module
from app.services.activity_delivery import ActivityDeliveryManager
from app.services.eligibility import EligibilityPolicy
from app.services.queue_manager import ELIGIBILITY_MEDIA_KEY, QueueManager, process_queue


@pytest.mark.asyncio
async def test_auth_waits_log_one_warning_per_tracker_and_interval(tmp_path, caplog):
    now = 1000.0
    queue = QueueManager(tmp_path / "auth_wait.db", clock=lambda: now)
    for event_type in ("sync_ratings", "simkl_sync_history"):
        for _ in range(3):
            queue.enqueue(event_type, {})
    trakt = MagicMock(spec=TraktClient)
    trakt._reauth_required = True
    simkl = MagicMock()
    simkl.is_enabled.return_value = True
    simkl.is_authenticated.return_value = False

    for now in (1000.0, 1005.0, 1300.0):
        assert await process_queue(trakt, queue, simkl_client=simkl) == {"processed": 0, "succeeded": 0, "failed": 0}

    assert (
        caplog.messages
        == [
            "Offline queue: 3 item(s) waiting for Trakt authentication or reauthorization.",
            "Offline queue: 3 item(s) waiting for Simkl authentication or reauthorization.",
        ]
        * 2
    )
    assert queue.get_pending_count() == 6
    assert all(item["retry_count"] == 0 for item in queue.get_pending())
    trakt.sync_ratings.assert_not_called()
    simkl.sync_history.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("has_client", [False, True])
async def test_simkl_unavailable_notice_does_not_throttle_auth_warning(tmp_path, caplog, has_client):
    queue = QueueManager(tmp_path / "simkl_wait.db", clock=lambda: 1000.0)
    item_id = queue.enqueue("simkl_sync_history", {})
    trakt = MagicMock(spec=TraktClient)
    simkl = MagicMock()
    simkl.is_enabled.return_value = False
    simkl.is_authenticated.return_value = False
    caplog.set_level("INFO", logger="queue_manager")

    idle = {"processed": 0, "succeeded": 0, "failed": 0}
    assert await process_queue(trakt, queue, simkl_client=simkl if has_client else None) == idle
    assert await process_queue(trakt, queue, simkl_client=simkl if has_client else None) == idle
    simkl.is_enabled.return_value = True
    assert await process_queue(trakt, queue, simkl_client=simkl) == idle

    assert [(record.levelname, record.getMessage()) for record in caplog.records if record.name == "queue_manager"] == [
        ("INFO", "Offline queue: 1 item(s) waiting because Simkl is unavailable."),
        ("WARNING", "Offline queue: 1 item(s) waiting for Simkl authentication or reauthorization."),
    ]
    assert queue.get_item(item_id)["status"] == "pending"
    assert queue.get_item(item_id)["retry_count"] == 0
    simkl.sync_history.assert_not_called()


@pytest.mark.asyncio
async def test_queue_retry_warns_once_and_recovery_logs_a_summary(tmp_path, caplog):
    queue = QueueManager(tmp_path / "retry_log.db")
    item_id = queue.enqueue("sync_ratings", {"movies": [{"ids": {"trakt": 123}, "rating": 8}]})
    tracker = MagicMock(spec=TraktClient)
    tracker.sync_ratings = AsyncMock(side_effect=[{"status": 503, "error": "HTTP 503"}, {"added": {"movies": 1}}])
    caplog.set_level("INFO", logger="queue_manager")

    assert await process_queue(tracker, queue) == {"processed": 1, "succeeded": 0, "failed": 1}
    assert queue.get_item(item_id)["status"] == "pending"
    assert await process_queue(tracker, queue) == {"processed": 1, "succeeded": 1, "failed": 0}
    assert caplog.messages == [
        f"Queued event {item_id} (sync_ratings) returned a temporary error; queue status is pending: HTTP 503",
        "Offline queue delivered 1 item(s).",
    ]


@pytest.mark.asyncio
async def test_queue_item_held_during_incognito_stays_held_after_resume(runtime):
    media = ParsedMedia(event="media.scrobble", username="viewer", media_type="movie", title="Private queue item")
    item_id = runtime.queue_mgr.enqueue("sync_history", {"movies": [{"ids": {"tmdb": 42}}]}, eligibility_media=media)
    tracker = MagicMock(spec=TraktClient)
    tracker.is_authenticated.return_value = True
    tracker.sync_history = AsyncMock(return_value={"added": {"movies": 1}})
    runtime.incognito_mgr.activate_pause("global")

    held = await process_queue(tracker, runtime.queue_mgr, eligibility_policy=runtime.multi_tracker.eligibility)
    assert held == {"processed": 0, "succeeded": 0, "failed": 0}
    assert runtime.queue_mgr.get_item(item_id)["status"] == "pending"

    runtime.incognito_mgr.resume_pause("global")
    retried = await process_queue(tracker, runtime.queue_mgr, eligibility_policy=runtime.multi_tracker.eligibility)
    assert retried == {"processed": 0, "succeeded": 0, "failed": 0}
    assert runtime.queue_mgr.get_item(item_id)["status"] == "pending"
    tracker.sync_history.assert_not_awaited()


@pytest.mark.asyncio
async def test_queue_redacts_errors_before_storage_and_when_reading_legacy_rows(runtime, monkeypatch):
    monkeypatch.setattr(runtime.config, "WEBHOOK_SECRET", "isolated-webhook-secret")
    queue = runtime.queue_mgr
    raw_error = "HTTP 503: /webhook?token=query-secret&source=plex, Bearer replay+secret/==, isolated-webhook-secret"
    safe_error = "HTTP 503: /webhook?token=●●●●●●●●&source=plex, Bearer ●●●●●●●●, ●●●●●●●●"
    payload = {"movies": [{"ids": {"trakt": 123}}]}
    item_id = queue.enqueue("sync_ratings", payload, error=raw_error, event_id="redaction-event")
    with sqlite3.connect(queue.db_path) as conn:
        assert conn.execute("SELECT last_error FROM queued_events WHERE id = ?", (item_id,)).fetchone() == (safe_error,)
        conn.execute("UPDATE queued_events SET last_error = ? WHERE id = ?", (raw_error, item_id))

    assert queue.get_pending()[0]["last_error"] == safe_error
    assert queue.get_item(item_id)["last_error"] == safe_error
    assert queue.get_operation(item_id).to_record()["last_error"] == safe_error

    tracker = MagicMock(spec=TraktClient)
    tracker.sync_ratings = AsyncMock(return_value={"status": 503, "error": raw_error})
    on_result = MagicMock()
    assert (await process_queue(tracker, queue, on_result=on_result))["failed"] == 1
    tracker.sync_ratings.assert_awaited_once_with(payload)
    on_result.assert_called_once_with("redaction-event", "sync_ratings", item_id, "queued", safe_error, 2)
    with sqlite3.connect(queue.db_path) as conn:
        assert conn.execute("SELECT last_error FROM queued_events WHERE id = ?", (item_id,)).fetchone() == (safe_error,)


@pytest.mark.asyncio
async def test_queued_trakt_rating_match_rejection_is_not_marked_success(runtime):
    queue = runtime.queue_mgr
    payload = {"movies": [{"ids": {"tmdb": 404}, "rating": 7}]}
    item_id = queue.enqueue("sync_ratings", payload)
    tracker = MagicMock(spec=TraktClient)
    tracker.sync_ratings = AsyncMock(
        return_value={"added": {"movies": 0}, "not_found": {"movies": [{"ids": {"tmdb": 404}}]}}
    )

    result = await process_queue(tracker, queue)

    assert result == {"processed": 1, "succeeded": 0, "failed": 1}
    assert queue.get_item(item_id)["status"] == "failed"
    assert "did not match" in queue.get_item(item_id)["last_error"]


@pytest.mark.parametrize(
    "event_type",
    [
        "scrobble_start",
        "scrobble_pause",
        "scrobble_stop",
        "sync_history",
        "sync_ratings",
        "sync_collection",
        "sync_watchlist",
        "simkl_sync_history",
    ],
)
@pytest.mark.asyncio
async def test_replay_uses_current_policy_then_sends_original_payload_to_selected_account(tmp_path, event_type):
    queue = QueueManager(tmp_path / "contract.db")
    item = ParsedMedia(event="media.scrobble", username="viewer", media_type="movie", title="Fixture")
    watched_at = "2030-01-02T03:04:05+00:00"
    is_simkl = event_type == "simkl_sync_history"
    if is_simkl:
        payload = {"media": item.model_dump(), "watched_at": watched_at}
    elif event_type.startswith("scrobble_"):
        payload = {"movie": {"ids": {"trakt": 42}}, "progress": 100}
    else:
        payload = {"movies": [{"ids": {"trakt": 42}, "watched_at": watched_at}]}
    item_id = queue.enqueue(event_type, payload, username="partner", event_id="origin", eligibility_media=item)
    profile, primary, simkl = MagicMock(spec=TraktClient), MagicMock(spec=TraktClient), MagicMock()
    profile.is_authenticated.return_value = True
    method = AsyncMock(return_value={"status": "success"})
    setattr(simkl if is_simkl else profile, "sync_history" if is_simkl else event_type, method)
    users = MagicMock()
    users.get_client.return_value = profile
    tracker_enabled, media_allowed = MagicMock(return_value=False), MagicMock(return_value=(False, "Filtered"))
    policy = EligibilityPolicy(tracker_enabled=tracker_enabled, media_filter=media_allowed)
    report = MagicMock()

    async def drain():
        return await process_queue(
            primary,
            queue,
            user_mgr=users,
            simkl_client=simkl,
            eligibility_policy=policy,
            on_result=report,
        )

    assert await drain() == {"processed": 0, "succeeded": 0, "failed": 0}
    tracker_enabled.assert_called_once_with("simkl" if is_simkl else "trakt")
    media_allowed.assert_not_called()
    tracker_enabled.return_value = True
    assert await drain() == {"processed": 0, "succeeded": 0, "failed": 0}
    assert queue.get_item(item_id)["status"] == "pending" and queue.get_item(item_id)["retry_count"] == 0
    method.assert_not_awaited()
    media_allowed.return_value = (True, "Eligible")
    assert await drain() == {"processed": 1, "succeeded": 1, "failed": 0}
    assert queue.get_item(item_id)["payload"] == payload
    assert report.call_args.args[:4] == ("origin", event_type, item_id, "success")
    assert not primary.mock_calls
    if is_simkl:
        users.get_client.assert_not_called()
        method.assert_awaited_once_with(item, watched_at=watched_at)
    else:
        assert all(call.args == ("partner",) for call in users.get_client.call_args_list)
        method.assert_awaited_once_with(payload)


@pytest.mark.asyncio
async def test_non_default_queue_work_waits_for_profile_resolver(tmp_path):
    queue = QueueManager(tmp_path / "profile.db")
    payload = {"movies": [{"ids": {"imdb": "tt1234567"}, "rating": 8}]}
    item_id = queue.enqueue("sync_ratings", payload, username="partner")
    default, partner = MagicMock(spec=TraktClient), MagicMock(spec=TraktClient)
    partner.is_authenticated.return_value = True
    partner.sync_ratings.return_value = {"status": "success"}
    assert (await process_queue(default, queue))["processed"] == 0
    assert queue.get_item(item_id)["status"] == "pending"
    resolver = MagicMock()
    resolver.get_client.return_value = partner
    assert (await process_queue(default, queue, user_mgr=resolver))["succeeded"] == 1
    resolver.get_client.assert_called_once_with("partner")
    partner.sync_ratings.assert_awaited_once_with(payload)
    default.sync_ratings.assert_not_awaited()


@pytest.mark.parametrize("event_type", ["sync_history", "sync_ratings"])
@pytest.mark.asyncio
async def test_legacy_item_without_filter_metadata_requires_review(tmp_path, event_type):
    queue = QueueManager(tmp_path / "legacy.db")
    item_id = queue.enqueue(event_type, {"movies": []}, event_id="legacy")
    tracker = MagicMock(spec=TraktClient)
    media_filter = MagicMock(return_value=(True, "Eligible"))
    policy = EligibilityPolicy(tracker_enabled=lambda _: True, media_filter=media_filter)
    report = MagicMock()
    result = await process_queue(tracker, queue, eligibility_policy=policy, on_result=report)
    assert result == {"processed": 0, "succeeded": 0, "failed": 1}
    assert queue.get_item(item_id)["status"] == "failed"
    assert report.call_args.args[:4] == ("legacy", event_type, item_id, "failed")
    assert "manual review required" in report.call_args.args[4]
    media_filter.assert_not_called()
    getattr(tracker, event_type).assert_not_awaited()


@pytest.mark.parametrize("event_type,after_expiry", [("sync_history", "failed"), ("sync_ratings", "completed")])
@pytest.mark.asyncio
async def test_cancelled_replay_retains_lease_and_applies_operation_recovery(tmp_path, event_type, after_expiry):
    now = [1000.0]
    queue = QueueManager(tmp_path / "cancel.db", clock=lambda: now[0])
    item_id = queue.enqueue(event_type, {"movies": []}, event_id="original")
    arrived = asyncio.Event()

    async def block(_payload):
        arrived.set()
        await asyncio.Event().wait()

    tracker = MagicMock(spec=TraktClient)
    write = AsyncMock(side_effect=block)
    setattr(tracker, event_type, write)
    task = asyncio.create_task(process_queue(tracker, queue))
    await asyncio.wait_for(arrived.wait(), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert queue.get_item(item_id)["status"] == "processing"
    assert (await process_queue(tracker, queue))["processed"] == 0
    write.side_effect = None
    write.return_value = {"status": "success"}
    now[0] += 300
    report = MagicMock()
    await process_queue(tracker, queue, on_result=report)
    assert queue.get_item(item_id)["status"] == after_expiry
    if event_type == "sync_history":
        write.assert_awaited_once()
        assert queue.retry_failed_item(item_id, "original") == "confirmation_required"
        assert report.call_args.args[:4] == ("original", event_type, item_id, "failed")
    else:
        assert write.await_count == 2
        assert report.call_args.args[:4] == ("original", event_type, item_id, "success")


@pytest.mark.asyncio
@pytest.mark.parametrize("event_type", ["sync_history", "scrobble_stop", "simkl_sync_history", "simkl_scrobble_stop"])
async def test_expired_history_claim_updates_activity_for_manual_recovery(tmp_path, event_type):
    now = [1000.0]
    queue = QueueManager(tmp_path / "expired-activity.db", clock=lambda: now[0])
    event = {"event_id": "expired-event"}
    log = MagicMock()
    log.sanitize_line.side_effect = lambda text: text
    delivery = ActivityDeliveryManager(
        events=[event], save_events=MagicMock(), queue=queue, log_manager=log, notifier=MagicMock()
    )
    item_id = queue.enqueue(event_type, {}, event_id="expired-event")
    delivery.record_queue_delivery("expired-event", event_type, item_id, "queued", "HTTP 429", 1)
    queue.claim_pending(limit=1)
    now[0] += 301
    callback = MagicMock(side_effect=delivery.record_queue_delivery)
    result = await process_queue(MagicMock(), queue, on_result=callback)
    assert result["processed"] == 0
    callback.assert_called_once()
    assert queue.get_item(item_id)["status"] == "failed"
    assert event["delivery_status"] == "failed"
    detail = next(d for d in event["tracker_delivery_details"].values() if d.get("queue_item_id") == item_id)
    assert detail["state"] == "failed" and detail["category"] == "transient"
    assert queue.retry_failed_item(item_id, "expired-event") == "confirmation_required"
    await process_queue(MagicMock(), queue, on_result=callback)
    callback.assert_called_once()


@pytest.mark.asyncio
async def test_concurrent_queue_workers_dispatch_a_claimed_item_once(tmp_path):
    queue = QueueManager(tmp_path / "concurrent_queue.db")
    queue.enqueue("sync_ratings", {"movies": []}, event_id="event-1")
    request_started = asyncio.Event()
    allow_response = asyncio.Event()

    async def delayed_rating_sync(_payload):
        request_started.set()
        await allow_response.wait()
        return {"status": 201}

    client = MagicMock(spec=TraktClient)
    client.sync_ratings = AsyncMock(side_effect=delayed_rating_sync)
    first_worker = asyncio.create_task(process_queue(client, queue))
    await asyncio.wait_for(request_started.wait(), timeout=2)

    second_result = await process_queue(client, queue)
    assert second_result == {"processed": 0, "succeeded": 0, "failed": 0}
    assert client.sync_ratings.await_count == 1
    assert queue.get_pending_count() == 1

    allow_response.set()
    first_result = await first_worker
    assert first_result["succeeded"] == 1
    assert client.sync_ratings.await_count == 1
    assert queue.get_pending_count() == 0


@pytest.mark.asyncio
async def test_uncertain_history_write_requires_confirmation_after_transient_failure(tmp_path):
    queue = QueueManager(tmp_path / "uncertain_history.db")
    item_id = queue.enqueue("sync_history", {"movies": []}, event_id="event-2")
    client = MagicMock(spec=TraktClient)
    client.sync_history = AsyncMock(return_value={"status": 503, "error": "HTTP 503"})

    result = await process_queue(client, queue)

    item = queue.get_item(item_id)
    assert result["failed"] == 1
    assert item["status"] == "failed"
    assert "outcome uncertain" in item["last_error"].lower()
    client.sync_history.assert_awaited_once()
    assert queue.retry_failed_item(item_id, "event-2") == "confirmation_required"
    assert queue.retry_failed_item(item_id, "event-2", confirm_duplicate_history=True) == "queued"


@pytest.mark.asyncio
async def test_manual_simkl_history_retry_uses_simkl_and_preserves_confirmation_gate(tmp_path):
    queue = QueueManager(tmp_path / "simkl_history.db")
    item_id = queue.enqueue(
        "simkl_sync_history",
        {
            "media": {
                "event": "manual.scrobble",
                "username": "admin",
                "media_type": "movie",
                "title": "Example Movie",
                "progress": 100.0,
                "ids": {"imdb": "tt1234567"},
            },
            "watched_at": "2026-10-09T12:00:00+00:00",
        },
        error="Outcome uncertain after manual delivery; retry may duplicate watch history.",
        event_id="event-simkl",
        status="failed",
    )
    assert queue.retry_failed_item(item_id, "event-simkl") == "confirmation_required"
    assert queue.retry_all_failed() == 0
    assert queue.retry_failed_item(item_id, "event-simkl", confirm_duplicate_history=True) == "queued"

    simkl = MagicMock()
    simkl.is_enabled.return_value = True
    simkl.is_authenticated.return_value = True
    simkl.sync_history = AsyncMock(return_value={"status": "success"})
    updates = []
    result = await process_queue(
        MagicMock(spec=TraktClient),
        queue,
        simkl_client=simkl,
        on_result=lambda *args: updates.append(args),
    )

    assert result == {"processed": 1, "succeeded": 1, "failed": 0}
    simkl.sync_history.assert_awaited_once()
    media_arg = simkl.sync_history.await_args.args[0]
    assert media_arg.title == "Example Movie"
    assert simkl.sync_history.await_args.kwargs["watched_at"] == "2026-10-09T12:00:00+00:00"
    assert updates[0][0:4] == ("event-simkl", "simkl_sync_history", item_id, "success")
    assert queue.get_event_queue_state("event-simkl", tracker="simkl") == "success"


@pytest.mark.asyncio
async def test_manual_simkl_rate_limit_stays_queued_for_automatic_retry(tmp_path):
    queue = QueueManager(tmp_path / "simkl_rate_limit.db")
    item_id = queue.enqueue(
        "simkl_sync_history",
        {"media": {"event": "manual.scrobble", "username": "admin", "media_type": "movie", "title": "Example"}},
        event_id="event-rate-limit",
    )
    simkl = MagicMock()
    simkl.is_enabled.return_value = True
    simkl.is_authenticated.return_value = True
    simkl.sync_history = AsyncMock(return_value={"status": "error", "code": 429, "error": "rate_limited"})

    result = await process_queue(MagicMock(spec=TraktClient), queue, simkl_client=simkl)

    assert result["failed"] == 1
    assert queue.get_item(item_id)["status"] == "pending"
    assert queue.get_pending_count() == 1


@pytest.mark.parametrize("event_type", ["sync_history", "scrobble_stop", "simkl_sync_history"])
def test_stale_history_claim_is_failed_for_manual_recovery(tmp_path, event_type):
    now = [1000.0]
    queue = QueueManager(tmp_path / "stale_history.db", clock=lambda: now[0])
    item_id = queue.enqueue(event_type, {"movie": {"title": "Example"}}, event_id="event-3")
    assert queue.claim_pending()[0]["status"] == "processing"

    now[0] += 301

    # Claiming again expires the old lease but does not automatically replay history.
    assert queue.claim_pending() == []
    stale = queue.get_item(item_id)
    assert stale["status"] == "failed"
    assert queue.retry_failed_item(item_id, "event-3") == "confirmation_required"


@pytest.mark.asyncio
@pytest.mark.parametrize("blocked_tracker", ["trakt", "simkl"])
async def test_disconnected_destination_does_not_starve_other_queued_work(tmp_path, blocked_tracker):
    queue = QueueManager(tmp_path / "disconnected.db")
    blocked_id = queue.enqueue(
        "sync_history" if blocked_tracker == "trakt" else "simkl_sync_history",
        {},
        username="disconnected",
    )
    ready_id = queue.enqueue("sync_ratings", {"movies": []}, username="connected")
    disconnected = MagicMock()
    disconnected.is_authenticated.return_value = False
    connected = MagicMock(spec=TraktClient)
    connected.is_authenticated.return_value = True
    connected.sync_ratings = AsyncMock(return_value={"status": 201})
    users = MagicMock()
    users.get_client.side_effect = lambda user: disconnected if user == "disconnected" else connected

    result = await process_queue(connected, queue, user_mgr=users, max_items=1)

    assert result == {"processed": 1, "succeeded": 1, "failed": 0}
    connected.sync_ratings.assert_awaited_once()
    assert queue.get_item(ready_id)["status"] == "completed"
    assert queue.get_item(blocked_id)["status"] == "pending"
    assert queue.get_item(blocked_id)["retry_count"] == 0


@pytest.mark.parametrize("legacy_version", [1, 2, 3])
@pytest.mark.parametrize("restore", [False, True])
def test_legacy_queue_migration_preserves_retry_state_without_guessing_provenance(tmp_path, legacy_version, restore):
    database = tmp_path / "legacy_queue.db"
    with sqlite3.connect(database) as connection:
        connection.execute(
            """CREATE TABLE queued_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL DEFAULT 'default',
                event_type TEXT NOT NULL,
                payload TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                retry_count INTEGER NOT NULL DEFAULT 0,
                last_error TEXT DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending',
                completed_at INTEGER DEFAULT NULL,
                event_id TEXT DEFAULT NULL
            )"""
        )
        if legacy_version >= 2:
            connection.execute("ALTER TABLE queued_events ADD COLUMN claimed_at INTEGER DEFAULT NULL")
        if legacy_version == 3:
            connection.execute("ALTER TABLE queued_events ADD COLUMN source_context TEXT DEFAULT NULL")
        connection.execute(f"PRAGMA user_version = {legacy_version}")
        connection.execute(
            """INSERT INTO queued_events (username, event_type, payload, created_at, retry_count, status, event_id)
               VALUES ('recipient', 'sync_history', '{"movies": []}', 123, 2, 'failed', 'previous-event')"""
        )
        if legacy_version == 3:
            source = {"service": "emby", "instance": "fixture-server", "account": "viewer", "session_id": "one"}
            connection.execute("UPDATE queued_events SET source_context = ?", (json.dumps(source),))

    if restore:
        queue = QueueManager(tmp_path / "active_queue.db")
        queue.enqueue("sync_ratings", {"movies": []}, username="another-user")
        queue.restore_snapshot(database.read_bytes())
    else:
        queue = QueueManager(database)
    with sqlite3.connect(queue.db_path) as connection:
        schema_version = connection.execute("PRAGMA user_version").fetchone()[0]
        columns = {row[1] for row in connection.execute("PRAGMA table_info(queued_events)")}
    assert schema_version == 4
    assert {"claimed_at", "source_context"} <= columns
    assert queue.get_pending_count() == 0
    row = queue.get_item(1)
    assert (row["retry_count"], row["status"], row["event_id"]) == (2, "failed", "previous-event")
    operation = queue.get_operation(1)
    if legacy_version == 3:
        assert operation.context.source.account == "viewer"
        assert operation.context.playback.scoped_key == ("emby", "fixture-server", "viewer", "one")
    else:
        assert operation.context.source.account is None
        assert operation.context.source.service is None
        assert operation.context.playback is None
    assert operation.context.timing.occurred_at is None


def test_older_queue_worker_refuses_household_simkl_rows(tmp_path, monkeypatch):
    database = tmp_path / "upgraded.db"
    queue = QueueManager(database)
    media = ParsedMedia(
        event="media.scrobble", username="viewer", media_type="movie", title="Fixture film", progress=95
    )
    payload = {"media": media.model_dump(), "watched_at": "2026-12-11T00:00:00+00:00"}
    item_id = queue.enqueue("simkl_sync_history", payload, username="partner", eligibility_media=media, household=True)

    # The previous release uses the same version check with a maximum of v3.
    with monkeypatch.context() as older_release:
        older_release.setattr(queue_module, "QUEUE_SCHEMA_VERSION", 3)
        old_queue = QueueManager(database)
        with pytest.raises(RuntimeError, match="uses a newer schema"):
            old_queue.claim_pending()

    item = queue.get_item(item_id, include_eligibility=True)
    assert item["payload"] == payload
    assert item["status"] == "pending" and item["username"] == "partner"
    assert item[ELIGIBILITY_MEDIA_KEY]["household"] is True


@pytest.mark.asyncio
async def test_prepared_simkl_completion_keeps_its_identity_across_queue_restore(tmp_path):
    live = QueueManager(tmp_path / "live.db", clock=lambda: 2000)
    backup = QueueManager(tmp_path / "saved.db", clock=lambda: 2000)
    first = ParsedMedia(event="media.scrobble", username="viewer", media_type="movie", title="Live film", progress=95)
    second = first.model_copy(update={"title": "Restored film"})
    watched_at = "2026-12-11T00:00:00+00:00"
    options = {"native_stop": False, "watched_at": watched_at}
    pending = live.prepare_simkl_completion(first, source_service=None, **options)
    restored = backup.prepare_simkl_completion(second, source_service=None, **options)
    assert pending.item_id == restored.item_id
    snapshot = backup.backup_snapshot()
    assert snapshot is not None
    live.restore_snapshot(snapshot)

    assert not live.attach_prepared_simkl_completion(pending, "fixture-live-event")
    stale_send = AsyncMock(return_value={"status": "success"})
    result, retry = await live.send_simkl_completion(first, stale_send, prepared=pending, **options)
    assert result["status"] == "skipped" and retry is None
    stale_send.assert_not_awaited()
    row = live.get_item(restored.item_id)
    assert row["status"] == "pending" and row["event_id"] is None
    assert row["payload"]["media"]["title"] == second.title

    assert live.attach_prepared_simkl_completion(restored, "fixture-restored-event")
    assert live.get_item(restored.item_id)["event_id"] == "fixture-restored-event"
    send_restored = AsyncMock(return_value={"status": "success"})
    result, retry = await live.send_simkl_completion(second, send_restored, prepared=restored, **options)
    assert result["status"] == "success" and retry is None
    send_restored.assert_awaited_once()
    assert live.get_item(restored.item_id) is None


@pytest.mark.asyncio
async def test_queue_retries_unrelated_and_confirmed_allowed_items_when_saved_exclusions_exist(runtime):
    from app.services.incognito_manager import PlaybackSessionIdentity

    manager = runtime.incognito_mgr
    now = manager._clock()
    skipped = manager.decide_viewing(
        PlaybackSessionIdentity("jellyfin", "server-a", "acct-a", "skipped-sess", native_item_id="item-42"),
        owner_id=None,
        started_at=now - 20,
        media_type="movie",
        canonical_ids={"tmdb": 42},
    )
    assert manager.skip_session(skipped.decision_id)

    # 1. Unrelated movie queued from Plex (no confirmed session ID) must retry
    #    despite an existing saved movie exclusion.
    unrelated = ParsedMedia(
        event="media.scrobble",
        username="viewer",
        media_type="movie",
        title="Unrelated Movie",
        server_type="plex",
        ids={"tmdb": 999},
        duration_ms=5_400_000,
    )
    unrelated_id = runtime.queue_mgr.enqueue(
        "sync_history", {"movies": [{"ids": {"tmdb": 999}}]}, eligibility_media=unrelated
    )

    # 2. Confirmed allowed rewatch of movie 42 on Jellyfin must retry.
    rewatch_id = PlaybackSessionIdentity("jellyfin", "server-a", "acct-a", "rewatch-sess", native_item_id="item-42")
    assert (
        manager.decide_viewing(
            rewatch_id,
            owner_id=None,
            started_at=now + 10,
            media_type="movie",
            canonical_ids={"tmdb": 42},
        ).decision
        == "allowed"
    )
    rewatch = ParsedMedia(
        event="media.scrobble",
        username="viewer",
        media_type="movie",
        title="Rewatched Movie",
        server_type="jellyfin",
        rating_key="item-42",
        ids={"tmdb": 42},
        duration_ms=5_400_000,
        raw_payload={"ServerId": "server-a", "UserId": "acct-a", "PlaySessionId": "rewatch-sess"},
    )
    rewatch_queue_id = runtime.queue_mgr.enqueue(
        "sync_history", {"movies": [{"ids": {"tmdb": 42}}]}, eligibility_media=rewatch
    )

    # 3. Unconfirmed retry for excluded movie 42 must remain held.
    ambiguous = ParsedMedia(
        event="media.scrobble",
        username="viewer",
        media_type="movie",
        title="Private Movie",
        server_type="plex",
        ids={"tmdb": 42},
        duration_ms=5_400_000,
    )
    ambiguous_id = runtime.queue_mgr.enqueue(
        "sync_history", {"movies": [{"ids": {"tmdb": 42}}]}, eligibility_media=ambiguous
    )

    tracker = MagicMock(spec=TraktClient)
    tracker.is_authenticated.return_value = True
    tracker.sync_history = AsyncMock(return_value={"added": {"movies": 1}})

    result = await process_queue(tracker, runtime.queue_mgr, eligibility_policy=runtime.multi_tracker.eligibility)
    assert result == {"processed": 2, "succeeded": 2, "failed": 0}
    assert runtime.queue_mgr.get_item(unrelated_id)["status"] == "completed"
    assert runtime.queue_mgr.get_item(rewatch_queue_id)["status"] == "completed"
    assert runtime.queue_mgr.get_item(ambiguous_id)["status"] == "pending"
