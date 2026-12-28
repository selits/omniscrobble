"""Automated Background Cloud Reconciliation Manager for Omniscrobble.

Manages periodic background reconciliation tasks:
- Automated Letterboxd watch diary RFC-4180 CSV snapshots (data/exports/letterboxd_diary.csv)
- Two-way media server (Plex/Jellyfin/Emby) watched status reconciliation
- Cross-tracker reconciliation (Trakt <-> Simkl)
- Content Bridge (*Arr) watchlist acquisition
- Concurrency mutex lock (asyncio.Lock) preventing collisions with manual reconciliation
- Persistent telemetry state in data/sync_state.json
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from math import isfinite
from pathlib import Path
from threading import Lock
from typing import Any, Callable, Optional

from app.clocks import Clock, resolve_clock
from app.config import Config
from app.services.atomic_writer import atomic_write_json, atomic_write_text
from app.services.log_manager import sanitize_credentials, sanitize_diagnostic_data

logger = logging.getLogger("omniscrobble.cloud_sync")

_SYNC_TASKS = ("letterboxd_export", "server_reconciliation", "cross_tracker_sync", "arr_watchlist")


class CloudSyncManager:
    """Orchestrates automated background cloud synchronization, exports, and reconciliation."""

    def __init__(
        self,
        config: type[Config] = Config,
        *,
        settings: Any = None,
        clock: Clock | None = None,
        sanitize_text: Callable[[str], str] = sanitize_credentials,
    ):
        self._clock = resolve_clock(clock)
        self._sanitize_text = sanitize_text
        self.config = config
        self._settings = settings
        self.base_dir = getattr(config, "BASE_DIR", Path("."))
        self.data_dir = self.base_dir / "data"
        self.exports_dir = self.data_dir / "exports"
        self.state_file = self.data_dir / "sync_state.json"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.exports_dir.mkdir(parents=True, exist_ok=True)

        self.sync_mutex = asyncio.Lock()
        self._snapshot_lock = Lock()
        self.on_diary_snapshot_written: Callable[[], None] | None = None
        self._last_state: dict[str, Any] = self._load_state()

    @property
    def settings(self) -> Any:
        if self._settings is not None:
            return self._settings
        from app.services.settings_manager import settings_mgr

        return settings_mgr

    def _load_state(self) -> dict[str, Any]:
        """Load persistent sync state from disk with safe defaults."""
        default_state: dict[str, Any] = {
            "last_run_timestamp": None,
            "last_run_status": "never_run",
            "items_reconciled": 0,
            "next_scheduled_run": None,
            "errors": [],
            "tasks": dict.fromkeys(_SYNC_TASKS),
            "recent_history_imports": [],
        }
        if self.state_file.exists():
            try:
                with open(self.state_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, dict):
                        default_state.update(sanitize_diagnostic_data(data, self._sanitize_text))
            except Exception as e:
                logger.error("Failed to read sync state: %s", self._sanitize_text(str(e)))
        return default_state

    def _save_state(self) -> None:
        """Persist sync telemetry to disk."""
        try:
            atomic_write_json(self.state_file, self._last_state)
        except Exception as e:
            logger.error("Failed to save sync state: %s", self._sanitize_text(str(e)))

    def get_status(self) -> dict[str, Any]:
        """Return current background sync telemetry."""
        state = dict(self._last_state)
        state["is_running"] = self.sync_mutex.locked()
        return state

    def _diary_snapshot_path(self) -> Path:
        path = self.exports_dir / "letterboxd_diary.csv"
        if self.exports_dir.is_symlink() or path.is_symlink():
            raise OSError("Letterboxd snapshot targets must not be symbolic links.")
        return path

    def _diary_snapshot_pending_marker(self) -> Path:
        marker = self.exports_dir / ".letterboxd_diary.csv.pending"
        if self.exports_dir.is_symlink() or marker.is_symlink():
            raise OSError("Letterboxd snapshot targets must not be symbolic links.")
        return marker

    def _mark_diary_snapshot_pending(self, marker: Path) -> None:
        self.exports_dir.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(marker, os.O_CREAT | os.O_WRONLY, 0o600)
        os.close(descriptor)

    def invalidate_diary_snapshot(self, *, mark_pending: bool = False) -> bool:
        """Remove an existing projection before a restore can fail partway through."""
        with self._snapshot_lock:
            path = self._diary_snapshot_path()
            marker = self._diary_snapshot_pending_marker()
            existed = path.is_file()
            if existed:
                if mark_pending:
                    self._mark_diary_snapshot_pending(marker)
                path.unlink(missing_ok=True)
                return True
            return mark_pending and marker.is_file()

    def write_diary_snapshot(
        self, diary: Any, *, existing_only: bool = False, invalidate_existing: bool = False
    ) -> dict[str, Any] | None:
        """Replace the app-managed CSV with a fresh policy-checked projection."""
        with self._snapshot_lock:
            path = self._diary_snapshot_path()
            marker = self._diary_snapshot_pending_marker()
            existed = path.is_file()
            pending = marker.is_file()
            if existing_only and not existed and not pending:
                return None
            if invalidate_existing and existed:
                # A failed privacy refresh must not leave an export made under the old policy,
                # while keeping the pending marker so a later retry or recovery rebuilds it.
                self._mark_diary_snapshot_pending(marker)
                path.unlink(missing_ok=True)
            csv = diary.generate_csv()
            atomic_write_text(path, csv)
            marker.unlink(missing_ok=True)
        if self.on_diary_snapshot_written is not None:
            self.on_diary_snapshot_written()
        return {"status": "success", "file": path.name, "bytes": len(csv.encode("utf-8"))}

    def get_public_status(self) -> dict[str, Any]:
        """Give public callers a summary without copying free text from providers or disk."""
        state = self.get_status()
        run_status = state.get("last_run_status")
        items = state.get("items_reconciled")
        errors = state.get("errors")
        duration = state.get("duration_seconds")
        if run_status not in ("never_run", "success", "partial_error", "error"):
            run_status = "unknown"
        summary: dict[str, Any] = {
            "last_run_status": run_status,
            "items_reconciled": items if type(items) is int else 0,
            "is_running": state["is_running"],
            "error_count": len(errors) if isinstance(errors, list) else 0,
            "tasks": dict.fromkeys(_SYNC_TASKS),
        }
        for field in ("last_run_timestamp", "next_scheduled_run"):
            summary[field] = None
            value = state.get(field)
            if isinstance(value, str):
                try:
                    summary[field] = datetime.fromisoformat(value).isoformat()
                except ValueError:
                    pass
        if type(duration) is int or (type(duration) is float and isfinite(duration)):
            summary["duration_seconds"] = duration
        if state.get("trigger") in ("scheduled", "manual"):
            summary["trigger"] = state["trigger"]
        tasks = state.get("tasks")
        if isinstance(tasks, dict):
            for name in _SYNC_TASKS:
                task = tasks.get(name)
                if not isinstance(task, dict):
                    continue
                status = task.get("status")
                known_statuses = ("success", "clean", "skipped", "error", "partial_error")
                task_summary = {"status": status if status in known_statuses else "unknown"}
                for field in ("items_reconciled", "bytes"):
                    if type(task.get(field)) is int:
                        task_summary[field] = task[field]
                summary["tasks"][name] = task_summary
        return summary

    async def run_sync_cycle(
        self,
        trigger: str = "scheduled",
        letterboxd_client: Optional[Any] = None,
        reverse_sync_mgr: Optional[Any] = None,
        cross_tracker_sync: Optional[Any] = None,
        arr_bridge: Optional[Any] = None,
    ) -> dict[str, Any]:
        """Execute a full background synchronization and export cycle with concurrency protection."""
        if self.sync_mutex.locked():
            return {
                "status": "conflict",
                "message": "A synchronization operation is already in progress.",
            }

        async with self.sync_mutex:
            start_time = datetime.fromtimestamp(self._clock(), timezone.utc)
            items_reconciled = 0
            errors: list[str] = []
            task_results: dict[str, Any] = {}

            logger.info("Starting automated cloud reconciliation cycle (trigger: %s)", self._sanitize_text(trigger))

            def record_failure(task: str, label: str, exc: Exception) -> None:
                message = self._sanitize_text(str(exc))
                summary = f"{label} failed: {message}"
                logger.error("%s", summary)
                errors.append(summary)
                task_results[task] = {"status": "error", "error": message}

            def record_reconciliation(
                task: str,
                label: str,
                result: dict[str, Any],
                *,
                completed_status: str,
                success_key: str,
            ) -> None:
                nonlocal items_reconciled
                count = result.get(success_key, 0)
                failed = result.get("failed", 0)
                status = result["status"]
                items_reconciled += count

                if status == "in_progress":
                    task_results[task] = {"status": "skipped", "reason": "Reconciliation is already in progress"}
                elif status != completed_status or failed:
                    message = result.get("message") or f"{failed} reconciliation writes failed"
                    record_failure(task, label, RuntimeError(message))
                    if count:
                        task_results[task]["status"] = "partial_error"
                else:
                    task_results[task] = {"status": "success" if count else "skipped"}

                task_results[task].update(
                    items_reconciled=count,
                    items_failed=failed,
                    items_skipped=result.get("skipped", 0),
                )
                if "manual_conflicts_skipped" in result:
                    task_results[task]["manual_conflicts_skipped"] = result["manual_conflicts_skipped"]
                if task == "server_reconciliation":
                    imports = [
                        item
                        for item in result.get("items", [])
                        if isinstance(item, dict)
                        and item.get("action") == "sync_to_trakt"
                        and item.get("status") == "success"
                    ]
                    if imports:
                        recorded_at = datetime.fromtimestamp(self._clock(), timezone.utc).isoformat()
                        existing = self._last_state.get("recent_history_imports", [])
                        history = (
                            [item for item in existing if isinstance(item, dict)] if isinstance(existing, list) else []
                        )
                        history.extend(
                            {
                                "item_id": item.get("id"),
                                "source": item.get("source_server"),
                                "destination": "trakt",
                                "media_type": item.get("media_type"),
                                "title": self._sanitize_text(str(item.get("title") or "")),
                                "year": item.get("year"),
                                "ids": dict(item.get("ids") or {}),
                                "source_watched_at": item.get("source_watched_at"),
                                "recorded_at": recorded_at,
                                "trigger": trigger,
                            }
                            for item in imports
                        )
                        self._last_state["recent_history_imports"] = history[-500:]

            # 1. Automated Letterboxd Diary Export Snapshot
            try:
                if letterboxd_client is None:
                    raise ValueError("letterboxd_client must be supplied for a sync cycle")
                task_results["letterboxd_export"] = self.write_diary_snapshot(letterboxd_client)
            except Exception as e:
                record_failure("letterboxd_export", "Letterboxd export", e)

            # 2. Automated Two-Way Media Server Reconciliation
            try:
                if reverse_sync_mgr is None:
                    raise ValueError("reverse_sync_mgr must be supplied for a sync cycle")
                r_mgr = reverse_sync_mgr

                recon_settings = self.settings.get_reconciliation_settings(mask_token=False)
                active_server = recon_settings.get("server_type", "plex")
                server_client = getattr(r_mgr, active_server, None)

                if server_client and getattr(server_client, "is_configured", lambda: False)():
                    discrepancies = await r_mgr.scan_discrepancies(server=active_server, require_fresh=True)
                    if discrepancies:
                        recon_res = await r_mgr.execute_reconciliation(
                            server=active_server,
                            direction=recon_settings.get("direction_default", "all"),
                            preview_items=discrepancies,
                            trigger="cloud",
                        )
                        record_reconciliation(
                            "server_reconciliation",
                            "Server reconciliation",
                            recon_res,
                            completed_status="success",
                            success_key="reconciled",
                        )
                        task_results["server_reconciliation"]["server"] = active_server
                    else:
                        task_results["server_reconciliation"] = {
                            "status": "clean",
                            "server": active_server,
                            "items_reconciled": 0,
                        }
                else:
                    task_results["server_reconciliation"] = {
                        "status": "skipped",
                        "reason": f"Server '{active_server}' not configured",
                    }
            except Exception as e:
                record_failure("server_reconciliation", "Server reconciliation", e)

            # 3. Cross-Tracker Reconciliation (Trakt <-> Simkl)
            try:
                if cross_tracker_sync is None:
                    raise ValueError("cross_tracker_sync must be supplied for a sync cycle")
                c_sync = cross_tracker_sync

                if self.settings.is_tracker_enabled("simkl") and c_sync.simkl.is_authenticated():
                    discrepancies = await c_sync.scan_discrepancies(require_fresh=True)
                    if discrepancies:
                        # The fresh scan populated the cache. No other task runs
                        # before execute_sync copies it and claims the worker.
                        cross_res = await c_sync.execute_sync(wait_for_completion=True)
                        record_reconciliation(
                            "cross_tracker_sync",
                            "Cross-tracker sync",
                            cross_res,
                            completed_status="completed",
                            success_key="success",
                        )
                    else:
                        task_results["cross_tracker_sync"] = {
                            "status": "clean",
                            "items_reconciled": 0,
                        }
                else:
                    task_results["cross_tracker_sync"] = {
                        "status": "skipped",
                        "reason": "Simkl not enabled or unauthenticated",
                    }
            except Exception as e:
                record_failure("cross_tracker_sync", "Cross-tracker sync", e)

            # 4. Content Bridge Watchlist Synchronization
            try:
                if arr_bridge is None:
                    raise ValueError("arr_bridge must be supplied for a sync cycle")
                a_bridge = arr_bridge

                if self.config.AUTO_ADD_FROM_WATCHLIST and (
                    a_bridge.sonarr.is_configured or a_bridge.radarr.is_configured
                ):
                    arr_res = await a_bridge.sync_watchlist()
                    task_results["arr_watchlist"] = {"status": "success", "result": arr_res}
                else:
                    task_results["arr_watchlist"] = {"status": "skipped", "reason": "Watchlist acquisition disabled"}
            except Exception as e:
                record_failure("arr_watchlist", "Arr watchlist sync", e)

            # Finalize Telemetry State
            end_time = datetime.fromtimestamp(self._clock(), timezone.utc)
            duration_s = round((end_time - start_time).total_seconds(), 2)
            cycle_status = "success"
            if errors:
                cycle_status = "error" if len(errors) == len(task_results) and not items_reconciled else "partial_error"

            interval_hours = (
                self.settings.get_background_cloud_sync_interval_hours()
                if self.settings is not None
                else int(getattr(self.config, "BACKGROUND_CLOUD_SYNC_INTERVAL_HOURS", 24))
            )
            next_run = (end_time + timedelta(hours=interval_hours)).isoformat() if interval_hours > 0 else None

            self._last_state = sanitize_diagnostic_data(
                {
                    "last_run_timestamp": end_time.isoformat(),
                    "last_run_status": cycle_status,
                    "duration_seconds": duration_s,
                    "items_reconciled": items_reconciled,
                    "next_scheduled_run": next_run,
                    "trigger": trigger,
                    "errors": errors,
                    "tasks": task_results,
                    "recent_history_imports": self._last_state.get("recent_history_imports", []),
                },
                self._sanitize_text,
            )
            self._save_state()

            logger.info(
                f"Completed cloud reconciliation cycle ({cycle_status}): "
                f"{items_reconciled} items reconciled in {duration_s}s. Next run: {next_run}"
            )
            return dict(self._last_state)


@lru_cache(maxsize=1)
def _legacy_default() -> CloudSyncManager:
    """Construct the compatibility default only when explicitly requested."""
    Config.ensure_environment()
    return CloudSyncManager()


def __getattr__(name: str) -> Any:
    if name == "cloud_sync_mgr":
        return _legacy_default()
    raise AttributeError(name)
