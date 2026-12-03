"""Lifecycle behavior through service dependencies, without HTTP composition."""

import asyncio
import logging
from datetime import datetime, timezone
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
import pytest_asyncio

from app.composition import build_services
from app.lifecycle import ApplicationLifecycle
from tests.test_composition import owned_config

WORKER_NAMES = (
    "queue",
    "reconciliation",
    "heartbeat",
    "digest",
    "acquisition",
    "partner_refresh",
    "token_monitor",
    "cloud_sync",
)


async def wait():
    await asyncio.Event().wait()


def workers():
    return dict.fromkeys(WORKER_NAMES, wait)


@pytest_asyncio.fixture
async def lifecycle(tmp_path, worker_time):
    config = owned_config(tmp_path)
    config.SIMKL_ENABLED = False
    config.ANILIST_ENABLED = False
    config.MAL_ENABLED = False
    services = build_services(config)
    owner = ApplicationLifecycle(
        config,
        services,
        logging.getLogger("lifecycle-test"),
        clock=lambda: worker_time[0],
        monotonic=lambda: worker_time[0],
    )
    try:
        yield owner
    finally:
        await owner.aclose()


@pytest.fixture
def worker_time():
    return [1_700_000_000.0]


@pytest.mark.parametrize(
    "provider,automatic,interval,cloud,expected_acquisition",
    [
        (None, True, 60, 24, False),
        ("sonarr", True, 60, 24, True),
        ("radarr", True, 60, 24, True),
        ("overseerr", True, 60, 24, True),
        ("sonarr", False, 60, 0, False),
        ("sonarr", True, 0, 0, False),
    ],
)
@pytest.mark.asyncio
async def test_worker_selection_and_shutdown_keep_existing_conditions(
    lifecycle, monkeypatch, provider, automatic, interval, cloud, expected_acquisition
):
    lifecycle.config.AUTO_ADD_FROM_WATCHLIST = automatic
    lifecycle.config.ARR_WATCHLIST_INTERVAL = interval
    lifecycle.config.BACKGROUND_CLOUD_SYNC_INTERVAL_HOURS = cloud
    if provider:
        monkeypatch.setattr(getattr(lifecycle.services.acquisition, provider), "base_url", "https://test.invalid")
        monkeypatch.setattr(getattr(lifecycle.services.acquisition, provider), "api_key", "test-key")
    expected = {"queue", "reconciliation", "heartbeat", "digest", "partner_refresh", "token_monitor"}
    if expected_acquisition:
        expected.add("acquisition")
    if cloud:
        expected.add("cloud_sync")
    async with lifecycle.lifespan(workers()):
        assert set(lifecycle.services.worker_tasks) == expected
        tasks = list(lifecycle.services.worker_tasks.values())
        assert all(not task.done() for task in tasks)
    assert all(task.cancelled() for task in tasks)
    assert not lifecycle.services.worker_tasks
    assert lifecycle.services.logs.archive_handler.stream is None


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.asyncio
async def test_startup_reconciliation_is_owned_and_obeys_settings(lifecycle, monkeypatch, enabled):
    services = lifecycle.services
    monkeypatch.setattr(services.reconciliation.plex, "is_configured", lambda: True)
    monkeypatch.setattr(services.settings, "get_reconciliation_settings", lambda **kwargs: {"sync_on_startup": enabled})
    monkeypatch.setattr(services.reconciliation, "run_startup_sync", wait)
    async with lifecycle.lifespan(workers()):
        assert ("startup_reconciliation" in services.worker_tasks) is enabled
        recovery = services.worker_tasks.get("startup_reconciliation")
    if enabled:
        assert recovery.cancelled()


@pytest.mark.asyncio
async def test_rejected_second_lifespan_preserves_running_workers_clients_and_logs(lifecycle):
    session = lifecycle.services.trackers.simkl.get_client()
    async with lifecycle.lifespan(workers()):
        tasks = dict(lifecycle.services.worker_tasks)
        with pytest.raises(RuntimeError, match="already running"):
            async with lifecycle.lifespan(workers()):
                pytest.fail("second lifespan entered")
        assert lifecycle.services.worker_tasks == tasks
        assert all(not task.done() for task in tasks.values())
        assert not session.is_closed
        assert lifecycle.services.logs.archive_handler.stream is not None
    assert session.is_closed


@pytest.mark.parametrize("phase", ["startup", "body"])
@pytest.mark.asyncio
async def test_primary_failure_survives_worker_client_and_archive_cleanup_failures(lifecycle, monkeypatch, phase):
    services = lifecycle.services
    original = ValueError("primary failure")
    failing_close = AsyncMock(side_effect=RuntimeError("client close failed"))
    monkeypatch.setattr(services.trackers.trakt, "close", failing_close)
    session = services.trackers.simkl.get_client()
    close_logs = services.logs.close

    def archive_failure():
        close_logs()
        raise RuntimeError("archive close failed")

    monkeypatch.setattr(services.logs, "close", archive_failure)
    if phase == "startup":
        monkeypatch.setattr(services.trackers.trakt, "get_token_info", Mock(side_effect=original))
    with pytest.raises(ValueError) as caught:
        async with lifecycle.lifespan(workers()):
            raise original
    assert caught.value is original
    failing_close.assert_awaited_once()
    assert session.is_closed
    assert not services.worker_tasks
    assert services.logs.archive_handler.stream is None
    # Teardown after a failed close never closes the same resources again.
    await lifecycle.aclose()
    failing_close.assert_awaited_once()


@pytest.mark.asyncio
async def test_worker_error_is_reported_after_dispatch_and_clients_are_drained(lifecycle):
    original = RuntimeError("worker failed")

    async def broken():
        raise original

    callbacks = workers()
    callbacks["queue"] = broken
    session = lifecycle.services.trackers.simkl.get_client()
    with pytest.raises(RuntimeError) as caught:
        async with lifecycle.lifespan(callbacks):
            dispatch = lifecycle.create_task(wait())
            await asyncio.sleep(0)
    assert caught.value is original
    assert dispatch.cancelled()
    assert session.is_closed
    assert not lifecycle.pending_tasks
    assert not lifecycle.services.worker_tasks


@pytest.mark.parametrize(
    "name,run_seconds,expected_delays",
    [
        ("queue", 5, [1, 5, 15]),
        ("heartbeat", 5, [1, 5, 15]),
        ("queue", 4.9, []),
        ("heartbeat", 0, []),
        ("reconciliation", 60, []),
    ],
)
@pytest.mark.asyncio
async def test_worker_restart_budget_and_terminal_health(
    lifecycle, worker_time, monkeypatch, name, run_seconds, expected_delays
):
    origin = worker_time[0]
    status = lifecycle.services.worker_status
    calls = []
    delays = []
    error = RuntimeError("provider failed at /webhook?token=worker-credential&source=fixture")
    reason = "provider failed at /webhook?token=●●●●●●●●&source=fixture"

    async def broken():
        assert status[name]["status"] == "running"
        calls.append(worker_time[0])
        worker_time[0] += run_seconds
        lifecycle.worker_heartbeat(name)
        raise error

    async def backoff(delay):
        delays.append(delay)
        state = status[name]
        assert state["status"] == "restarting" and state["restart_count"] == len(delays)
        assert state["last_error"] == reason
        assert state["last_restart_at"] == datetime.fromtimestamp(worker_time[0], timezone.utc).isoformat()
        worker_time[0] += delay

    monkeypatch.setattr(lifecycle, "_sleep", backoff)
    callbacks = {**workers(), name: broken}
    with pytest.raises(RuntimeError) as caught:
        async with lifecycle.lifespan(callbacks):
            task = lifecycle.services.worker_tasks[name]
            assert await asyncio.gather(task, return_exceptions=True) == [error]
            assert lifecycle.services.worker_tasks[name] is task
            restart_time = (
                {"last_restart_at": datetime.fromtimestamp(calls[-1] - expected_delays[-1], timezone.utc).isoformat()}
                if expected_delays
                else {}
            )
            assert status[name] == {
                "status": "failed",
                "started_at": datetime.fromtimestamp(origin, timezone.utc).isoformat(),
                "last_heartbeat_at": datetime.fromtimestamp(worker_time[0], timezone.utc).isoformat(),
                "last_heartbeat_monotonic": worker_time[0],
                "finished_at": datetime.fromtimestamp(worker_time[0], timezone.utc).isoformat(),
                "last_error": reason,
                "restart_count": len(expected_delays),
                **restart_time,
            }
            assert "worker-credential" not in "\n".join(lifecycle.services.logs.get_buffer_logs())
    assert caught.value is error
    assert len(calls) == len(expected_delays) + 1 and delays == expected_delays
    assert not lifecycle.services.worker_tasks


@pytest.mark.asyncio
async def test_worker_restart_budget_resets_after_a_healthy_hour(lifecycle, worker_time, monkeypatch):
    durations = [5, 5, 5, 3600, 5, 5, 5, 5]
    delays = []

    async def fails_after_each_run():
        duration = durations.pop(0)
        worker_time[0] += duration
        raise RuntimeError("transient worker failure")

    async def advance(delay):
        delays.append(delay)
        worker_time[0] += delay

    monkeypatch.setattr(lifecycle, "_sleep", advance)
    with pytest.raises(RuntimeError, match="transient worker failure"):
        await lifecycle._run_worker("queue", fails_after_each_run, restartable=True)

    assert delays == [1, 5, 15, 1, 5, 15]


@pytest.mark.asyncio
async def test_shutdown_cancels_worker_backoff_without_restarting(lifecycle, worker_time, monkeypatch):
    backing_off = asyncio.Event()
    attempts = []

    async def broken():
        attempts.append(worker_time[0])
        worker_time[0] += 6
        raise RuntimeError("temporary worker failure")

    async def backoff(delay):
        assert delay == 1
        backing_off.set()
        await wait()

    monkeypatch.setattr(lifecycle, "_sleep", backoff)
    async with lifecycle.lifespan({**workers(), "queue": broken}):
        await asyncio.wait_for(backing_off.wait(), timeout=2)
        task = lifecycle.services.worker_tasks["queue"]
        assert lifecycle.services.worker_status["queue"]["status"] == "restarting"
    assert task.cancelled() and len(attempts) == 1
    assert lifecycle.services.worker_status["queue"]["status"] == "stopped"
    assert lifecycle.services.worker_status["queue"]["restart_count"] == 1


@pytest.mark.asyncio
async def test_dispatch_health_counts_outcomes_and_preserves_oldest_pending_age(lifecycle, worker_time):
    old_release, new_release = asyncio.Event(), asyncio.Event()

    async def broken():
        await old_release.wait()
        raise RuntimeError("Authorization: Bearer dispatch+credential/=")

    state = lifecycle.services.dispatch_status
    oldest = lifecycle.create_task(broken())
    worker_time[0] += 30
    newest = lifecycle.create_task(new_release.wait())
    cancelled = lifecycle.create_task(wait())
    cancelled.cancel()
    await asyncio.gather(cancelled, return_exceptions=True)
    assert state["pending"] == 2 and state["cancelled"] == 1
    assert state["oldest_pending_monotonic"] == worker_time[0] - 30
    old_release.set()
    with pytest.raises(RuntimeError):
        await oldest
    assert state["pending"] == 1 and state["failed"] == 1
    assert state["last_failure"] == "Authorization: Bearer ●●●●●●●●"
    assert state["last_failure_monotonic"] == state["oldest_pending_monotonic"] == worker_time[0]
    new_release.set()
    await newest
    assert state["pending"] == 0 and state["oldest_pending_monotonic"] is None and state["completed"] == 1
    assert not lifecycle.pending_tasks


@pytest.mark.asyncio
async def test_periodic_return_is_reported_while_startup_completion_is_expected(lifecycle, monkeypatch):
    async def finished():
        return None

    services = lifecycle.services
    monkeypatch.setattr(services.reconciliation.plex, "is_configured", lambda: True)
    monkeypatch.setattr(services.settings, "get_reconciliation_settings", lambda **kwargs: {"sync_on_startup": True})
    monkeypatch.setattr(services.reconciliation, "run_startup_sync", finished)
    async with lifecycle.lifespan({**workers(), "queue": finished}):
        await asyncio.gather(*(services.worker_tasks[name] for name in ("queue", "startup_reconciliation")))
        assert services.worker_status["startup_reconciliation"]["status"] == "completed"
        assert services.worker_status["queue"]["status"] == "completed"
        logs = "\n".join(services.logs.get_buffer_logs())
        assert "Background worker queue exited unexpectedly" in logs
        assert "Background worker startup_reconciliation exited unexpectedly" not in logs


@pytest.mark.asyncio
async def test_concurrent_shutdown_survives_cancelled_waiter_and_closes_once(lifecycle, monkeypatch):
    entered, release = asyncio.Event(), asyncio.Event()
    session = lifecycle.services.trackers.simkl.get_client()
    close_graph = lifecycle.services.aclose

    async def delayed_close():
        entered.set()
        await release.wait()
        await close_graph()

    close = AsyncMock(side_effect=delayed_close)
    monkeypatch.setattr(lifecycle.services, "aclose", close)
    dispatch = lifecycle.create_task(wait())
    first = asyncio.create_task(lifecycle.aclose())
    await entered.wait()
    second = asyncio.create_task(lifecycle.aclose())
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    assert not session.is_closed
    rejected = wait()
    with pytest.raises(RuntimeError, match="shutting down"):
        lifecycle.create_task(rejected)
    assert rejected.cr_frame is None
    release.set()
    await second
    await lifecycle.aclose()
    assert dispatch.cancelled()
    assert session.is_closed
    close.assert_awaited_once()
    with pytest.raises(RuntimeError, match="shutting down"):
        async with lifecycle.lifespan(workers()):
            pytest.fail("closed lifecycle restarted")


@pytest.mark.asyncio
async def test_dispatch_task_creation_failure_releases_coroutine(lifecycle, monkeypatch):
    coroutine = wait()
    with monkeypatch.context() as patch:
        patch.setattr(asyncio, "create_task", Mock(side_effect=RuntimeError("task creation failed")))
        with pytest.raises(RuntimeError, match="task creation failed"):
            lifecycle.create_task(coroutine)
    assert coroutine.cr_frame is None
    assert not lifecycle.pending_tasks


@pytest.mark.asyncio
async def test_shutdown_closes_owned_sessions_and_preserves_borrowed_session(lifecycle):
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200))) as external:
        tracker = lifecycle.services.trackers.simkl
        tracker._client = external
        tracker._external_client = True
        owned = lifecycle.services.trackers.anilist.get_client()
        async with lifecycle.lifespan(workers()):
            assert not owned.is_closed
        assert owned.is_closed
        assert not external.is_closed


@pytest.mark.asyncio
async def test_configured_kitsu_diagnostics_use_the_client_account_field(lifecycle, monkeypatch):
    kitsu = lifecycle.services.trackers.kitsu
    monkeypatch.setattr(kitsu, "is_configured", lambda: True)
    kitsu.user_name = "test-account"
    async with lifecycle.lifespan(workers()):
        logs = "\n".join(lifecycle.services.logs.get_buffer_logs())
        assert "Kitsu anime tracker connected (@test-account)" in logs


@pytest.mark.asyncio
async def test_partner_close_failure_does_not_skip_other_clients_or_mask_first_error(lifecycle, monkeypatch):
    services = lifecycle.services
    first = services.users.get_client("first-partner")
    second = services.users.get_client("second-partner")
    first_error = RuntimeError("partner close failed")
    failing_close = AsyncMock(side_effect=first_error)
    second_close = AsyncMock()
    primary_close = AsyncMock(side_effect=RuntimeError("primary close failed"))
    monkeypatch.setattr(first, "close", failing_close)
    monkeypatch.setattr(second, "close", second_close)
    monkeypatch.setattr(services.trackers.trakt, "close", primary_close)
    # Multiple cache keys must not create multiple owners for one client.
    services.users._tracker_clients[("alias", "trakt")] = first
    session = services.trackers.simkl.get_client()
    with pytest.raises(RuntimeError) as caught:
        await lifecycle.aclose()
    assert caught.value is first_error
    failing_close.assert_awaited_once()
    second_close.assert_awaited_once()
    primary_close.assert_awaited_once()
    assert not services.users._tracker_clients
    assert not services.users._clients
    assert session.is_closed
    assert services.logs.archive_handler.stream is None


@pytest.mark.asyncio
async def test_worker_creation_failure_releases_new_coroutine_and_existing_workers(lifecycle, monkeypatch):
    create_task = asyncio.create_task
    coroutines = []

    def fail_second(coroutine, **kwargs):
        coroutines.append(coroutine)
        if len(coroutines) == 2:
            raise RuntimeError("worker creation failed")
        return create_task(coroutine, **kwargs)

    monkeypatch.setattr(asyncio, "create_task", fail_second)
    with pytest.raises(RuntimeError, match="worker creation failed"):
        async with lifecycle.lifespan(workers()):
            pytest.fail("failed startup entered")
    assert coroutines[1].cr_frame is None
    assert coroutines[0].cr_frame is None
    assert not lifecycle.services.worker_tasks
    assert lifecycle.services.logs.archive_handler.stream is None
