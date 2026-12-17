"""Application lifecycle without importing HTTP routes or the production controller."""

from __future__ import annotations

import asyncio
import logging
import sys
import time
from collections.abc import AsyncIterator, Callable, Coroutine, Mapping
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, TypeVar

from app.clocks import Clock, Sleep, resolve_clock

if TYPE_CHECKING:
    from app.composition import ProductionServices
    from app.config import Config

Worker = Callable[[], Coroutine[Any, Any, None]]
T = TypeVar("T")


def _status_count(state: dict[str, object], name: str) -> int:
    value = state.get(name, 0)
    return value if isinstance(value, int) else 0


class ApplicationLifecycle:
    """Own worker/dispatch lifetimes; the service graph owns HTTP resources.

    Workers are supplied at startup so tests and composition can replace their
    behavior without constructing the HTTP controller. Clients remain lazy and
    borrowed sessions retain their adapter's existing ownership contract.
    """

    def __init__(
        self,
        config: type[Config],
        services: ProductionServices,
        logger: logging.Logger,
        *,
        clock: Clock | None = None,
        monotonic: Clock | None = None,
        sleep: Sleep | None = None,
    ) -> None:
        self.config = config
        self.services = services
        self.logger = logger
        self._clock = resolve_clock(clock)
        self._monotonic = time.monotonic if monotonic is None else monotonic
        self._sleep = services.sleep if sleep is None else sleep
        self.pending_tasks: set[asyncio.Task[Any]] = set()
        self._dispatch_started: dict[asyncio.Task[Any], float] = {}
        self.services.dispatch_status.setdefault("pending", 0)
        self.services.dispatch_status.setdefault("completed", 0)
        self.services.dispatch_status.setdefault("cancelled", 0)
        self.services.dispatch_status.setdefault("failed", 0)
        self._running = False
        self._closing = False
        self._close_task: asyncio.Task[None] | None = None

    def create_task(self, coroutine: Coroutine[Any, Any, T]) -> asyncio.Task[T]:
        if self._closing:
            coroutine.close()
            raise RuntimeError("Application is shutting down")
        with self.services.logs.capture_context():
            try:
                task = asyncio.create_task(coroutine)
            except BaseException:
                coroutine.close()
                raise
            self.pending_tasks.add(task)
            self._dispatch_started[task] = self._monotonic()
            self.services.dispatch_status["pending"] = _status_count(self.services.dispatch_status, "pending") + 1
            self._refresh_pending_dispatch_age()
            task.add_done_callback(self._dispatch_finished)
        return task

    def _dispatch_finished(self, task: asyncio.Task[Any]) -> None:
        self.pending_tasks.discard(task)
        self._dispatch_started.pop(task, None)
        state = self.services.dispatch_status
        state["pending"] = max(0, _status_count(state, "pending") - 1)
        self._refresh_pending_dispatch_age()
        if task.cancelled():
            state["cancelled"] = _status_count(state, "cancelled") + 1
            return
        error = task.exception()
        if error is None:
            state["completed"] = _status_count(state, "completed") + 1
            return
        safe_error = self.services.logs.sanitize_line(str(error))
        state["failed"] = _status_count(state, "failed") + 1
        state["last_failure"] = safe_error
        state["last_failure_at"] = self._timestamp()
        state["last_failure_monotonic"] = self._monotonic()
        self.logger.error("Background dispatch failed: %s", safe_error)

    def _refresh_pending_dispatch_age(self) -> None:
        started = min(self._dispatch_started.values(), default=None)
        self.services.dispatch_status["oldest_pending_monotonic"] = started

    def _timestamp(self) -> str:
        return datetime.fromtimestamp(self._clock(), timezone.utc).isoformat()

    def _start_worker(self, name: str, worker: Worker) -> asyncio.Task[None]:
        if name in self.services.worker_tasks:
            raise RuntimeError(f"Background worker {name} already started")
        restartable = name in {"queue", "heartbeat"}
        coroutine = self._run_worker(name, worker, restartable=restartable)
        try:
            task = asyncio.create_task(coroutine)
        except BaseException:
            coroutine.close()
            raise
        self.services.worker_tasks[name] = task
        started_at = self._timestamp()
        self.services.worker_status[name] = {
            "status": "running",
            "started_at": started_at,
            "last_heartbeat_at": started_at,
            "last_heartbeat_monotonic": self._monotonic(),
            "finished_at": None,
            "last_error": None,
            "restart_count": 0,
        }
        task.add_done_callback(lambda completed: self._worker_finished(name, completed))
        return task

    async def _run_worker(self, name: str, worker: Worker, *, restartable: bool) -> None:
        """Restart only workers whose writes have a bounded retry-safe contract."""
        restart_count = 0
        while True:
            started = self._monotonic()
            try:
                await worker()
                if self._closing:
                    raise asyncio.CancelledError
                return
            except asyncio.CancelledError:
                raise
            except Exception as error:
                lifetime = self._monotonic() - started
                if lifetime >= 3600:
                    restart_count = 0
                    state = self.services.worker_status.get(name)
                    if state is not None:
                        state["restart_count"] = 0
                # Preserve fail-fast startup behavior for broken worker construction
                # and immediate programming errors.
                if not restartable or lifetime < 5.0 or restart_count >= 3:
                    raise
                restart_count += 1
                delay = (1.0, 5.0, 15.0)[restart_count - 1]
                safe_error = self.services.logs.sanitize_line(str(error))
                state = self.services.worker_status.get(name)
                if state is not None:
                    state["status"] = "restarting"
                    state["last_error"] = safe_error
                    state["restart_count"] = restart_count
                    state["last_restart_at"] = self._timestamp()
                self.logger.error(
                    "Background worker %s failed; restarting in %.0fs (%s/3): %s",
                    name,
                    delay,
                    restart_count,
                    safe_error,
                )
                await self._sleep(delay)
                if state is not None:
                    state["status"] = "running"

    def worker_heartbeat(self, name: str) -> None:
        """Record that an owned worker completed its wait and entered a cycle."""
        state = self.services.worker_status.get(name)
        if state is not None and state.get("status") == "running":
            state["last_heartbeat_at"] = self._timestamp()
            state["last_heartbeat_monotonic"] = self._monotonic()
            state["last_error"] = None

    def _worker_finished(self, name: str, task: asyncio.Task[None]) -> None:
        """Record worker termination without exposing unsanitized exceptions."""
        state = dict(self.services.worker_status.get(name, {}))
        state["finished_at"] = self._timestamp()
        if task.cancelled():
            state["status"] = "stopped"
            state["last_error"] = None
        else:
            error = task.exception()
            if error is None:
                state["status"] = "completed"
                state["last_error"] = None
                if name != "startup_reconciliation":
                    self.logger.warning("Background worker %s exited unexpectedly", name)
            else:
                state["status"] = "failed"
                state["last_error"] = self.services.logs.sanitize_line(str(error))
                self.logger.error("Background worker %s failed: %s", name, state["last_error"])
        self.services.worker_status[name] = state

    @asynccontextmanager
    async def lifespan(self, workers: Mapping[str, Worker]) -> AsyncIterator[None]:
        # Reject re-entry before installing cleanup: a second context must never
        # close resources belonging to the context that is already running.
        if self._running or self.services.worker_tasks:
            raise RuntimeError("Application lifespan is already running")
        if self._closing:
            raise RuntimeError("Application is shutting down")
        self._running = True
        with self.services.logs.capture_context():
            try:
                for name in ("queue", "reconciliation", "heartbeat", "digest"):
                    self._start_worker(name, workers[name])
                if (
                    self.config.AUTO_ADD_FROM_WATCHLIST
                    and self.config.ARR_WATCHLIST_INTERVAL > 0
                    and (
                        self.services.acquisition.sonarr.is_configured
                        or self.services.acquisition.radarr.is_configured
                        or self.services.acquisition.overseerr.is_configured
                    )
                ):
                    self._start_worker("acquisition", workers["acquisition"])
                for name in ("partner_refresh", "token_monitor"):
                    self._start_worker(name, workers[name])
                if self.config.BACKGROUND_CLOUD_SYNC_INTERVAL_HOURS > 0:
                    self._start_worker("cloud_sync", workers["cloud_sync"])
                if "backup_schedule" in workers:
                    self._start_worker("backup_schedule", workers["backup_schedule"])
                if "session_polling" in workers:
                    self._start_worker("session_polling", workers["session_polling"])
                self._startup_diagnostics()
                yield
            finally:
                unwinding = sys.exc_info()[0] is not None
                try:
                    await self.aclose()
                except Exception:
                    if not unwinding:
                        raise
                finally:
                    self._running = False

    async def aclose(self) -> None:
        """Drain tasks before closing clients, even if a caller is cancelled."""
        if self._close_task is not None and self._close_task.done():
            return
        if self._close_task is None:
            self._closing = True
            self._close_task = asyncio.create_task(self._close())
            # Observe failures even when cancellation interrupted the only waiter.
            self._close_task.add_done_callback(lambda task: None if task.cancelled() else task.exception())
        await asyncio.shield(self._close_task)

    async def _close(self) -> None:
        if self.services.event_bus is not None:
            self.services.event_bus.close()
        tasks = set(self.services.worker_tasks.values()) | self.pending_tasks
        for task in tasks:
            task.cancel()
        results = await asyncio.gather(*tasks, return_exceptions=True)
        self.pending_tasks.clear()
        self.services.worker_tasks.clear()
        failures = [result for result in results if isinstance(result, Exception)]
        try:
            await self.services.aclose()
        except Exception as close_error:
            failures.append(close_error)
        for error in failures:
            self.logger.error("Application cleanup failed: %s", self.services.logs.sanitize_line(str(error)))
        if failures:
            raise failures[0]

    def _startup_diagnostics(self) -> None:
        services = self.services
        # Startup self-diagnostics check
        if self.config.CONFIG_ENCRYPTION_KEY:
            self.logger.info("Startup Diagnostics: Configuration encryption key active (AES-256-GCM tokens at rest).")
        token_info = services.trackers.trakt.get_token_info()
        if not services.trackers.trakt.is_authenticated():
            self.logger.warning("Startup Diagnostics: Trakt is not authenticated. Visit /auth to link your account.")
        elif not token_info.get("healthy", False):
            self.logger.warning(f"Startup Diagnostics: Trakt token status is {token_info.get('status')}.")
        else:
            self.logger.info(
                f"Startup Diagnostics: Trakt token healthy (~{token_info.get('days_remaining')} days remaining)."
            )

        active_notifiers = [
            k
            for k, v in services.notifications.get_status().items()
            if v and k in ("discord", "telegram", "ntfy", "pushover", "gotify", "matrix")
        ]
        self.logger.info(f"Startup Diagnostics: Active notification channels: {active_notifiers or 'None'}")
        if self.config.ALLOWED_LIBRARIES:
            self.logger.info(f"Startup Diagnostics: Library whitelist active: {self.config.ALLOWED_LIBRARIES}")
        if self.config.EXCLUDED_LIBRARIES:
            self.logger.info(f"Startup Diagnostics: Library denylist active: {self.config.EXCLUDED_LIBRARIES}")
        if services.settings.is_sync_collection_enabled():
            self.logger.info("Startup Diagnostics: Trakt Collection sync enabled for library.new events.")
        if services.sonarr.is_configured:
            self.logger.info(f"Startup Diagnostics: Sonarr integration enabled ({self.config.SONARR_URL}).")
        if services.radarr.is_configured:
            self.logger.info(f"Startup Diagnostics: Radarr integration enabled ({self.config.RADARR_URL}).")
        if self.config.AUTO_ADD_FROM_WATCHLIST:
            self.logger.info(
                (
                    "Startup Diagnostics: Watchlist acquisition enabl"
                    "ed (interval: "
                    f"{self.config.ARR_WATCHLIST_INTERVAL}"
                    "s)."
                )
            )
        recon_startup = services.settings.get_reconciliation_settings(mask_token=False)
        if services.reconciliation.plex.is_configured():
            self.logger.info(
                (
                    "Startup Diagnostics: Plex API direct connection "
                    "configured ("
                    f"{services.reconciliation.plex.base_url}"
                    ")."
                )
            )
            if recon_startup.get("sync_on_startup", self.config.REVERSE_SYNC_ON_STARTUP):
                self._start_worker("startup_reconciliation", services.reconciliation.run_startup_sync)
        int_mins = recon_startup.get("interval_minutes", self.config.REVERSE_SYNC_INTERVAL)
        if int_mins > 0 and services.reconciliation.plex.is_configured():
            self.logger.info(f"Startup Diagnostics: Reverse sync interval active ({int_mins}m).")
        bg_sync_interval = getattr(self.config, "BACKGROUND_CLOUD_SYNC_INTERVAL_HOURS", 24)
        if bg_sync_interval > 0:
            self.logger.info(
                f"Startup Diagnostics: Background cloud reconciliation enabled ({bg_sync_interval}h interval)."
            )
        backup_schedule = services.settings.get_backup_schedule_settings()
        if backup_schedule.get("enabled"):
            self.logger.info(
                "Startup Diagnostics: Automated local backups enabled (every %sh; keep %s).",
                backup_schedule.get("interval_hours", 24),
                self.config.BACKUP_RETENTION_COUNT,
            )
        session_polling = services.settings.get_session_polling_settings()
        if session_polling.get("enabled"):
            polling_servers = [
                name
                for name in ("plex", "jellyfin", "emby")
                if bool((session_polling.get("servers") or {}).get(name, True))
            ]
            self.logger.info(
                "Startup Diagnostics: Session polling fallback enabled (every %ss; servers=%s).",
                session_polling.get("interval_seconds", 20),
                ",".join(polling_servers) or "none",
            )
        if services.trackers.simkl.is_enabled():
            if services.trackers.simkl.is_authenticated():
                self.logger.info(
                    "Startup Diagnostics: Simkl multi-tracker connected (@%s).",
                    services.trackers.simkl.user_name or "user",
                )
            else:
                self.logger.info(
                    "Startup Diagnostics: Simkl multi-tracker enabled (visit /auth/simkl to link account)."
                )
        if services.trackers.anilist.is_enabled():
            if services.trackers.anilist.is_authenticated():
                self.logger.info(
                    "Startup Diagnostics: AniList anime tracker connected (@%s).",
                    services.trackers.anilist.user_name or "user",
                )
            else:
                self.logger.info(
                    "Startup Diagnostics: AniList anime tracker enabled (visit /auth/anilist to link account)."
                )
        if services.trackers.mal.is_enabled():
            if services.trackers.mal.is_authenticated():
                self.logger.info(
                    "Startup Diagnostics: MyAnimeList anime tracker connected (@%s).",
                    services.trackers.mal.user_name or "user",
                )
            else:
                self.logger.info(
                    "Startup Diagnostics: MyAnimeList anime tracker enabled (visit /auth/mal to link account)."
                )
        if services.trackers.tmdb.is_configured():
            self.logger.info("Startup Diagnostics: TMDb universal tracker configured (v3/v4 sync enabled).")
        if services.trackers.letterboxd.is_configured():
            self.logger.info(
                "Startup Diagnostics: Letterboxd diary store active (@%s).",
                services.trackers.letterboxd.username or "user",
            )
