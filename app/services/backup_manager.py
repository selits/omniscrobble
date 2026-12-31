"""Backup archive creation, encrypted snapshot retention and staged restore service."""

from __future__ import annotations

import asyncio
import datetime
import io
import json
import logging
import os
import sqlite3
import stat
import zipfile
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import timezone
from functools import partial
from hashlib import sha256
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException

from app.services.backup_manifest import (
    BACKUP_FILES,
    PRIMARY_TOKENS,
    backup_category,
    checked_backup_path,
    write_restored_file,
)
from app.services.incognito_store import IncognitoStoreError
from app.services.queue_manager import QueueRestoreBusy
from app.services.retained_activity import visible_activity_json, visible_log_lines

if TYPE_CHECKING:
    from app.clients.anilist_client import AniListClient
    from app.clients.letterboxd_client import LetterboxdClient
    from app.clients.mal_client import MyAnimeListClient
    from app.clients.simkl_client import SimklClient
    from app.clients.tmdb_client import TMDbClient
    from app.clients.trakt_client import TraktClient
    from app.config import Config
    from app.services.arr_bridge import ArrBridgeManager
    from app.services.automation_rules import AutomationRulesManager
    from app.services.cloud_sync_manager import CloudSyncManager
    from app.services.cowatch_manager import CoWatchManager
    from app.services.cross_tracker_sync import CrossTrackerSyncManager
    from app.services.dashboard_auth_manager import DashboardAuthManager
    from app.services.household_manager import HouseholdManager
    from app.services.incognito_manager import IncognitoManager
    from app.services.log_manager import LogManager
    from app.services.match_override_manager import MatchOverrideManager
    from app.services.queue_manager import QueueManager
    from app.services.reverse_sync_manager import ReverseSyncManager
    from app.services.settings_manager import SettingsManager
    from app.services.user_manager import UserClientManager
    from app.services.watch_list_manager import WatchListManager

BACKUP_FORMAT_VERSION = 1

MAX_BACKUP_ENTRIES = 500

MAX_BACKUP_ARCHIVE_BYTES = 300 * 1024 * 1024

MAX_BACKUP_UNCOMPRESSED_BYTES = 256 * 1024 * 1024


@dataclass(kw_only=True)
class BackupManager:
    """Own archive creation, snapshot retention and validated staged restore."""

    config: type[Config]
    settings_mgr: SettingsManager
    incognito_mgr: IncognitoManager
    queue_mgr: QueueManager
    cowatch_mgr: CoWatchManager
    household_mgr: HouseholdManager
    watch_list_mgr: WatchListManager
    automation_rules_mgr: AutomationRulesManager
    dashboard_auth_mgr: DashboardAuthManager
    user_mgr: UserClientManager
    letterboxd: LetterboxdClient
    cross_tracker_sync: CrossTrackerSyncManager
    reverse_sync_mgr: ReverseSyncManager
    reverse_sync_config_updated: asyncio.Event
    arr_bridge: ArrBridgeManager
    cloud_sync_mgr: CloudSyncManager
    log_mgr: LogManager
    trakt: TraktClient
    simkl: SimklClient
    anilist: AniListClient
    mal: MyAnimeListClient
    tmdb: TMDbClient
    scrobble_stats: dict[str, int]
    events_file: Path
    stats_file: Path
    app_version: str
    logger: logging.Logger
    now: Callable[..., datetime.datetime]
    load_scrobble_stats: Callable[[], dict[str, int]]
    reload_recent_events_in_place: Callable[[], None]
    invalidate_arr_acquisition_config_cache: Callable[[], None]
    set_diary_snapshot_expiry: Callable[[float | None], None]
    refresh_diary_snapshot: Callable[..., Any]
    max_entries: int = MAX_BACKUP_ENTRIES
    max_archive_bytes: int = MAX_BACKUP_ARCHIVE_BYTES
    max_uncompressed_bytes: int = MAX_BACKUP_UNCOMPRESSED_BYTES
    write_restored_file_fn: Callable[[Path, bytes], None] = write_restored_file
    backup_schedule_config_updated: asyncio.Event | None = None
    session_polling_config_updated: asyncio.Event | None = None
    arr_watchlist_config_updated: asyncio.Event | None = None
    cloud_sync_config_updated: asyncio.Event | None = None
    on_max_event_history_changed: Callable[[], None] | None = None
    get_schedule_status: Callable[[], dict[str, Any]] | None = None
    match_override_mgr: MatchOverrideManager | None = None
    event_store: Any = None

    def backup_target(self, name: str) -> Path:
        """Map a portable archive name to its configured owner."""
        if name in PRIMARY_TOKENS:
            return Path(getattr(self.config, PRIMARY_TOKENS[name]))
        configured = {
            "data/settings.json": self.settings_mgr.settings_file,
            "data/events.json": self.events_file,
            "data/stats.json": self.stats_file,
            "data/queue.db": self.queue_mgr.db_path,
            "data/incognito.db": self.incognito_mgr.store.db_path,
            "data/cowatch_shows.json": self.cowatch_mgr.data_file,
            "data/cowatch_devices.json": self.cowatch_mgr.devices_file,
            "data/cowatch_settings.json": self.cowatch_mgr.settings_file,
            "data/household_rules.json": self.household_mgr.rules_file,
            "data/watch_lists.json": self.watch_list_mgr.file_path,
            "data/automation_rules.json": self.automation_rules_mgr.rules_file,
            "data/dashboard_accounts.json": self.dashboard_auth_mgr.accounts_file,
            "data/dashboard_accounts_audit.json": self.dashboard_auth_mgr.audit_file,
            "data/letterboxd_diary.json": self.letterboxd.data_file,
        }
        if self.cross_tracker_sync.provenance_file is not None:
            configured["data/cross_sync_provenance.json"] = self.cross_tracker_sync.provenance_file
        if self.match_override_mgr is not None:
            configured["data/match_overrides.json"] = self.match_override_mgr.file_path
        if name.startswith("data/tokens/"):
            return Path(self.user_mgr.tokens_dir) / name.removeprefix("data/tokens/")
        return Path(configured.get(name, self.config.BASE_DIR / name))

    def backup_names(self) -> set[str]:
        names = set(BACKUP_FILES)
        for directory, prefix, pattern in (
            (self.user_mgr.tokens_dir, "data/tokens/", "*.json"),
            (self.config.BASE_DIR / "data" / "logs", "data/logs/", "omniscrobble.log*"),
        ):
            if directory.is_dir() and not directory.is_symlink():
                names.update(name for path in directory.glob(pattern) if backup_category(name := prefix + path.name))
        return names

    def decode_archive(
        self, contents: bytes, passphrase: str = ""
    ) -> tuple[dict[str, bytes], dict[str, Any] | None, list[str]]:
        """Decrypt and validate a backup fully before any restore write is attempted."""
        if len(contents) > self.max_archive_bytes:
            raise HTTPException(status_code=400, detail="Backup exceeds the maximum upload size.")
        try:
            candidate = json.loads(contents) if contents.lstrip().startswith(b"{") else None
        except (ValueError, RecursionError):
            candidate = None

        from app.services.crypto_manager import decrypt_bytes, is_encrypted_payload

        if isinstance(candidate, dict) and is_encrypted_payload(candidate):
            if not passphrase:
                raise HTTPException(status_code=400, detail="Encrypted backup requires a passphrase to restore.")
            try:
                contents = decrypt_bytes(candidate, passphrase)
            except Exception as exc:
                raise HTTPException(
                    status_code=400, detail="Decryption failed - incorrect passphrase or corrupted backup"
                ) from exc
            if len(contents) > self.max_archive_bytes:
                raise HTTPException(status_code=400, detail="Backup exceeds the maximum expanded size.")

        try:
            with zipfile.ZipFile(io.BytesIO(contents), "r") as archive:
                infos = archive.infolist()
                if len(infos) > self.max_entries:
                    raise HTTPException(status_code=400, detail="Backup contains too many entries.")
                if sum(info.file_size for info in infos) > self.max_uncompressed_bytes:
                    raise HTTPException(status_code=400, detail="Backup exceeds the maximum expanded size.")
                files: dict[str, bytes] = {}
                manifest: dict[str, Any] | None = None
                warnings: list[str] = []
                total_decompressed_bytes = 0
                for info in infos:
                    name = info.orig_filename
                    normalized = name.removesuffix("/") if info.is_dir() else name
                    path = PurePosixPath(normalized)
                    if (
                        not normalized
                        or path.is_absolute()
                        or ".." in path.parts
                        or "\\" in name
                        or "\x00" in name
                        or normalized != path.as_posix()
                        or (path.parts and ":" in path.parts[0])
                    ):
                        raise HTTPException(status_code=400, detail="Backup contains an unsafe file path.")
                    mode = stat.S_IFMT(info.external_attr >> 16)
                    if mode not in (0, stat.S_IFDIR if info.is_dir() else stat.S_IFREG):
                        raise HTTPException(status_code=400, detail="Backup contains a symbolic link or special file.")
                    if info.is_dir():
                        if normalized not in {"data", "data/tokens", "data/logs"} or info.file_size:
                            raise HTTPException(status_code=400, detail="Backup contains an unsupported directory.")
                        continue
                    if normalized in files:
                        raise HTTPException(status_code=400, detail="Backup contains duplicate file paths.")
                    if normalized != "manifest.json" and backup_category(normalized) is None:
                        raise HTTPException(status_code=400, detail="Backup contains an unsupported file.")
                    remaining_bytes = self.max_uncompressed_bytes - total_decompressed_bytes
                    with archive.open(info, "r") as member:
                        raw = member.read(remaining_bytes + 1)
                    if len(raw) > remaining_bytes:
                        raise HTTPException(status_code=400, detail="Backup exceeds the maximum expanded size.")
                    total_decompressed_bytes += len(raw)
                    if normalized.endswith(".json"):
                        try:
                            document = json.loads(raw.decode("utf-8"))
                        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                            raise HTTPException(
                                status_code=400, detail=f"Backup contains invalid JSON: {normalized}"
                            ) from exc
                        if normalized != "manifest.json":
                            self.validate_document(normalized, document)
                    files[normalized] = raw

                if "manifest.json" in files:
                    manifest = json.loads(files.pop("manifest.json").decode("utf-8"))
                    if (
                        not isinstance(manifest, dict)
                        or type(manifest.get("format_version")) is not int
                        or manifest.get("format_version") != BACKUP_FORMAT_VERSION
                    ):
                        raise HTTPException(status_code=400, detail="Backup format version is not supported.")
                    manifest_paths = manifest.get("files")
                    if (
                        not isinstance(manifest_paths, list)
                        or not all(isinstance(path, str) for path in manifest_paths)
                        or len(manifest_paths) != len(files)
                        or set(manifest_paths) != set(files)
                    ):
                        raise HTTPException(status_code=400, detail="Backup manifest does not match archive contents.")
                else:
                    warnings.append("Legacy backup has no version manifest; file structure was validated.")
                if not files:
                    raise HTTPException(status_code=400, detail="Backup contains no restorable files.")
                return files, manifest, warnings
        except HTTPException:
            raise
        except (zipfile.BadZipFile, OSError, RuntimeError, ValueError, RecursionError, NotImplementedError) as exc:
            raise HTTPException(status_code=400, detail="Backup is not a valid, readable archive.") from exc

    def validate_document(self, name: str, document: Any) -> None:
        from app.services.crypto_manager import decrypt_payload, is_encrypted_payload

        credentials = backup_category(name) == "tracker credentials"
        if isinstance(document, dict) and document.get("encrypted") is True and not is_encrypted_payload(document):
            raise HTTPException(status_code=400, detail=f"Backup contains an invalid encrypted document: {name}")
        if is_encrypted_payload(document) and (credentials or name == "data/settings.json"):
            try:
                document = decrypt_payload(document, self.settings_mgr.crypto.effective_key)
            except Exception as exc:
                raise HTTPException(
                    status_code=400, detail=f"Cannot read encrypted file {name} with the configured encryption key."
                ) from exc

        def malformed() -> HTTPException:
            return HTTPException(status_code=400, detail=f"Backup contains an invalid document: {name}")

        if name in {"data/cowatch_shows.json", "data/cowatch_devices.json"}:
            if not isinstance(document, list) or not all(isinstance(row, str) for row in document):
                raise malformed()
            return
        if name == "data/household_rules.json":
            if not isinstance(document, list) or any(
                not isinstance(rule, dict)
                or any(
                    key in rule
                    and (not isinstance(rule[key], list) or not all(isinstance(value, str) for value in rule[key]))
                    for key in ("targets", "devices", "shows", "media_types")
                )
                for rule in document
            ):
                raise malformed()
            return
        if name in {"data/events.json", "data/letterboxd_diary.json", "data/dashboard_accounts_audit.json"}:
            if not isinstance(document, list) or not all(isinstance(row, dict) for row in document):
                raise malformed()
            return
        if not isinstance(document, dict):
            raise malformed()
        if credentials and not (isinstance(document.get("access_token"), str) and document["access_token"].strip()):
            raise malformed()
        if name == "data/cowatch_settings.json" and type(document.get("co_watch_movies")) is not bool:
            raise malformed()
        versioned = {
            "data/settings.json": ("schema_version", self.settings_mgr.SCHEMA_VERSION),
            "data/watch_lists.json": ("version", self.watch_list_mgr.VERSION),
            "data/dashboard_accounts.json": ("version", 1),
            "data/automation_rules.json": ("version", 1),
            "data/cross_sync_provenance.json": ("version", 1),
            "data/match_overrides.json": ("version", 1),
        }
        if name in versioned:
            field, maximum = versioned[name]
            version = document.get(field, 0)
            if type(version) is not int or not 0 <= version <= maximum:
                raise malformed()
        collections = {
            "data/dashboard_accounts.json": "accounts",
            "data/automation_rules.json": "rules",
            "data/cross_sync_provenance.json": "records",
            "data/match_overrides.json": "overrides",
        }
        if name in collections:
            rows = document.get(collections[name])
            if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
                raise malformed()
        try:
            if name == "data/watch_lists.json":
                self.watch_list_mgr._validate_document(document)
            elif name == "data/dashboard_accounts.json":
                self.dashboard_auth_mgr.validate_backup_accounts(document)
            elif name == "data/automation_rules.json":
                for rule in document["rules"]:
                    self.automation_rules_mgr.validate_rule(rule, existing_id=str(rule.get("id") or ""))
            elif name == "data/match_overrides.json" and self.match_override_mgr is not None:
                self.match_override_mgr._validate_document(document)
        except (TypeError, ValueError) as exc:
            raise malformed() from exc

    def build_restore_preview(
        self, files: dict[str, bytes], manifest: dict[str, Any] | None, warnings: list[str]
    ) -> dict[str, Any]:
        archive_names = set(files)
        if "data/incognito.db" not in archive_names:
            warnings.append(
                "Backup has no Incognito protection database. Existing protection will be retained; "
                "viewing writes will be held until protection coverage is verified."
            )
        existing = {
            name
            for name in self.backup_names()
            if self.backup_target(name).is_file()
            or (name == "data/events.json" and self.event_store is not None and self.event_store.has_events())
        }
        account_snapshot = files.get("data/dashboard_accounts.json")
        accounts = (
            json.loads(account_snapshot)["accounts"] if account_snapshot else self.dashboard_auth_mgr.list_accounts()
        )
        rule_snapshot = files.get("data/household_rules.json")
        rules = json.loads(rule_snapshot) if rule_snapshot else self.household_mgr.get_rules()
        owners = [account["username"] for account in accounts]
        owners.extend(target for rule in rules for target in (rule.get("targets") or []))
        token_prefix = "data/tokens/"
        inventory = self.user_mgr.inventory_legacy_token_files(
            owners,
            filenames=(name.removeprefix(token_prefix) for name in archive_names if name.startswith(token_prefix)),
        )
        held_tokens = {token_prefix + item["filename"] for item in inventory["ambiguous"]}
        if held_tokens:
            warnings.append("Tracker token files requiring explicit reassignment: " + ", ".join(sorted(held_tokens)))
        categories: dict[str, dict[str, list[str]]] = {}
        for name in sorted(existing | archive_names):
            label = backup_category(name)
            if label is None:
                continue
            category = categories.setdefault(label, {"replace": [], "preserve": []})
            if name not in archive_names:
                category["preserve"].append(name)
            elif name == "data/incognito.db":
                category.setdefault("merge", []).append(name)
            elif name in held_tokens:
                category.setdefault("requires_reassignment", []).append(name)
            else:
                category["replace"].append(name)

        source_version = manifest.get("app_version") if manifest else None
        return {
            "valid": True,
            "format_version": manifest.get("format_version") if manifest else None,
            "source_version": source_version,
            "source_created_at": manifest.get("created_at") if manifest else None,
            "current_version": self.app_version,
            "compatibility": "supported" if manifest else "legacy",
            "files": [
                {
                    "path": name,
                    "size_bytes": len(raw),
                    "category": backup_category(name),
                }
                for name, raw in sorted(files.items())
            ],
            "categories": categories,
            "warnings": warnings,
        }

    def write_backup_files(self, archive: zipfile.ZipFile) -> None:
        """Write only registered data, using owned snapshot and disclosure helpers."""
        permits_log_time = self.incognito_mgr.log_disclosure()
        try:
            for name in sorted(self.backup_names()):
                path = checked_backup_path(self.backup_target(name))
                if name == "data/incognito.db":
                    try:
                        archive.writestr(name, self.incognito_mgr.store.backup_snapshot())
                    except (IncognitoStoreError, OSError) as exc:
                        raise HTTPException(
                            status_code=503, detail="Incognito protection is unavailable for backup."
                        ) from exc
                elif name == "data/queue.db":
                    snapshot = self.queue_mgr.backup_snapshot()
                    if snapshot is not None:
                        archive.writestr(name, snapshot)
                elif name == "data/events.json":
                    raw_events: bytes | None = None
                    if self.event_store is not None and self.event_store.has_events():
                        raw_events = self.event_store.export_json_bytes()
                    elif path.is_file():
                        raw_events = path.read_bytes()
                    if raw_events is not None:
                        if len(raw_events) > self.max_uncompressed_bytes:
                            raise HTTPException(status_code=413, detail="Backup exceeds the maximum expanded size.")
                        events = visible_activity_json(raw_events, self.incognito_mgr.visible_activity)
                        archive.writestr(name, events)
                elif path.is_file():
                    if path.stat().st_size > self.max_uncompressed_bytes:
                        raise HTTPException(status_code=413, detail="Backup exceeds the maximum expanded size.")
                    if backup_category(name) == "log archives":
                        archive_lock = self.log_mgr.archive_handler.lock
                        with (
                            archive_lock if archive_lock is not None else nullcontext(),
                            path.open("rb") as source,
                            archive.open(name, "w") as target,
                        ):
                            for line in visible_log_lines(source, permits_log_time):
                                target.write(line)
                    else:
                        archive.write(path, arcname=name)
                if (
                    len(archive.filelist) >= self.max_entries
                    or sum(info.file_size for info in archive.filelist) > self.max_uncompressed_bytes
                ):
                    raise HTTPException(status_code=413, detail="Backup exceeds its entry or expanded size limit.")
        except (OSError, ValueError, sqlite3.Error) as exc:
            raise HTTPException(status_code=503, detail="A backup source is unsafe or unavailable.") from exc

    def build_backup_bytes(self, passphrase: str | None = None) -> tuple[bytes, str, str]:
        """Assemble a backup ZIP or encrypted envelope without requiring an HTTP request."""
        if self.queue_mgr.restore_blocks_claims:
            raise HTTPException(
                status_code=409, detail="Finish restoring the backup before exporting another snapshot."
            )

        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            self.write_backup_files(zf)
            manifest = json.dumps(
                {
                    "format_version": BACKUP_FORMAT_VERSION,
                    "app_version": self.app_version,
                    "created_at": self.now(timezone.utc).isoformat(),
                    "files": sorted(zf.namelist()),
                },
                indent=2,
            )
            if (
                sum(info.file_size for info in zf.filelist) + len(manifest.encode("utf-8"))
                > self.max_uncompressed_bytes
            ):
                raise HTTPException(status_code=413, detail="Backup exceeds the maximum expanded size.")
            zf.writestr("manifest.json", manifest)

        buffer.seek(0)
        zip_bytes = buffer.getvalue()
        if len(zip_bytes) > self.max_archive_bytes:
            raise HTTPException(status_code=413, detail="Backup exceeds the maximum download size.")
        key = passphrase or getattr(self.config, "CONFIG_ENCRYPTION_KEY", "")

        if key:
            from app.services.crypto_manager import encrypt_bytes

            encrypted_dict = encrypt_bytes(zip_bytes, key)
            encrypted_json = json.dumps(encrypted_dict, indent=2).encode("utf-8")
            if len(encrypted_json) > self.max_archive_bytes:
                raise HTTPException(status_code=413, detail="Encrypted backup exceeds the maximum download size.")
            filename = f"omniscrobble-backup-encrypted-{self.now().date().isoformat()}.json"
            return encrypted_json, "application/json", filename

        filename = f"omniscrobble-backup-{self.now().date().isoformat()}.zip"
        return zip_bytes, "application/zip", filename

    def _effective_retention_count(self) -> int:
        override = self.settings_mgr._settings.get("backup_retention_count")
        if isinstance(override, int) and not isinstance(override, bool):
            return max(1, min(50, override))
        return max(1, min(50, int(getattr(self.config, "BACKUP_RETENTION_COUNT", 5) or 5)))

    def list_snapshots(self) -> dict[str, Any]:
        """List locally retained backup snapshots without exposing their contents."""
        directory = self.config.BASE_DIR / "data" / "backups"
        snapshots = []
        if directory.is_dir():
            for path in sorted(
                directory.glob("omniscrobble-backup-*"), key=lambda item: item.stat().st_mtime, reverse=True
            ):
                if path.is_file() and not path.is_symlink():
                    stat_info = path.stat()
                    snapshots.append(
                        {
                            "filename": path.name,
                            "size_bytes": stat_info.st_size,
                            "created_at": datetime.datetime.fromtimestamp(stat_info.st_mtime, timezone.utc).isoformat(),
                        }
                    )
        payload: dict[str, Any] = {
            "snapshots": snapshots,
            "retention_count": self._effective_retention_count(),
        }
        if self.get_schedule_status is not None:
            payload["schedule"] = self.get_schedule_status()
        return payload

    def create_snapshot(self, passphrase: str | None = None) -> dict[str, Any]:
        """Create a local backup and apply the configured bounded retention count."""
        payload_bytes, _, filename = self.build_backup_bytes(passphrase=passphrase)
        directory = self.config.BASE_DIR / "data" / "backups"
        directory.mkdir(parents=True, exist_ok=True)
        if directory.is_symlink():
            raise HTTPException(status_code=400, detail="Backup directory must not be a symlink")
        timestamp = self.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        suffix = ".json" if filename.endswith(".json") else ".zip"
        path = directory / f"omniscrobble-backup-{timestamp}{suffix}"
        temporary = path.with_suffix(path.suffix + ".tmp")
        try:
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "wb") as snapshot_file:
                snapshot_file.write(payload_bytes)
                snapshot_file.flush()
                os.fsync(snapshot_file.fileno())
            os.replace(temporary, path)
            snapshots = sorted(
                (p for p in directory.glob("omniscrobble-backup-*") if p.is_file() and not p.is_symlink()),
                key=lambda item: item.stat().st_mtime,
                reverse=True,
            )
            retention_count = self._effective_retention_count()
            for stale in snapshots[retention_count:]:
                stale.unlink()
        finally:
            temporary.unlink(missing_ok=True)
        return {
            "created": path.name,
            "retained": min(len(snapshots), retention_count),
            "retention_count": retention_count,
        }

    def stage_restore(
        self, contents: bytes, passphrase: str
    ) -> tuple[dict[str, bytes], dict[str, Any] | None, list[str], dict[str, Path]]:
        files, manifest, warnings = self.decode_archive(contents, passphrase)
        try:
            targets = {name: checked_backup_path(self.backup_target(name)) for name in files}
            if len({path.resolve() for path in targets.values()}) != len(targets):
                raise ValueError("Backup entries map to the same restore target.")
            reserved = {self.queue_mgr.restore_hold_path.resolve()}
            for name in ("data/incognito.db", "data/queue.db"):
                if name in files or name == "data/incognito.db":
                    target = checked_backup_path(self.backup_target(name))
                    for suffix in ("-wal", "-shm", "-journal"):
                        sidecar = checked_backup_path(target.with_name(target.name + suffix))
                        reserved.add(sidecar.resolve())
            if any(path.resolve() in reserved for path in targets.values()):
                raise ValueError("A backup entry maps to a reserved restore or SQLite path.")
        except (OSError, RuntimeError, ValueError) as exc:
            raise HTTPException(
                status_code=400, detail="Backup contains an unsafe or overlapping restore target."
            ) from exc
        if "data/queue.db" in files:
            try:
                self.queue_mgr.validate_snapshot(files["data/queue.db"])
            except (sqlite3.Error, OSError, ValueError) as exc:
                raise HTTPException(status_code=400, detail="Offline queue backup failed validation.") from exc
        if "data/incognito.db" in files:
            try:
                coverage, _, _ = self.incognito_mgr.store.read_snapshot(files["data/incognito.db"])
            except (sqlite3.Error, OSError, ValueError) as exc:
                raise HTTPException(status_code=400, detail="Incognito protection backup failed validation.") from exc
            if coverage == "incomplete":
                warnings.append("The Incognito backup has incomplete protection coverage. Viewing writes will be held.")
        return files, manifest, warnings, targets

    def preview_restore(
        self,
        files: dict[str, bytes],
        manifest: dict[str, Any] | None,
        warnings: list[str],
    ) -> dict[str, Any]:
        local_status = self.incognito_mgr.global_status()
        if local_status.coverage == "incomplete":
            warnings.append("Local Incognito protection coverage is incomplete. Restoring a backup will keep the hold.")
        elif local_status.coverage == "unavailable":
            warnings.append("The local Incognito protection database must be accessible to apply a restore.")
        return self.build_restore_preview(files, manifest, warnings)

    @staticmethod
    def content_digest(files: dict[str, bytes]) -> str:
        digest = sha256()
        for name, payload in sorted(files.items()):
            digest.update(name.encode("utf-8") + b"\0" + sha256(payload).digest())
        return digest.hexdigest()

    def reload_restore_settings(self) -> None:
        self.settings_mgr._load_settings()
        if self.settings_mgr._loaded_schema_version is None:
            raise RuntimeError("Restored settings could not be loaded.")

    def reload_restore_tracker_configuration(self) -> None:
        for tracker, client in (("trakt", self.trakt), ("simkl", self.simkl), ("mal", self.mal)):
            credentials = self.settings_mgr.get_tracker_credentials(tracker, mask=False)
            client.update_credentials(client_id=credentials["client_id"], client_secret=credentials["client_secret"])
        tmdb_credentials = self.settings_mgr.get_tracker_credentials("tmdb", mask=False)
        self.tmdb.update_credentials(
            api_key=tmdb_credentials["api_key"],
            access_token=tmdb_credentials["access_token"],
            session_id=tmdb_credentials["session_id"],
        )

    def reload_restore_reconciliation(self) -> None:
        reconciliation = self.settings_mgr.get_reconciliation_settings(mask_token=False)
        self.reverse_sync_mgr.update_config(
            **{
                key: reconciliation.get(key)
                for key in (
                    "plex_url",
                    "plex_token",
                    "jellyfin_url",
                    "jellyfin_token",
                    "jellyfin_user_id",
                    "emby_url",
                    "emby_token",
                    "emby_user_id",
                )
            }
        )
        self.reverse_sync_config_updated.set()

    def reload_restore_acquisition(self) -> None:
        arr = self.settings_mgr.get_arr_settings(mask=False)
        self.arr_bridge.update_config(
            **{
                f"{service}_{key}": arr.get(f"{service}_{key}")
                for service in ("sonarr", "radarr", "overseerr")
                for key in ("url", "api_key")
            }
        )
        self.invalidate_arr_acquisition_config_cache()

    def reload_restore_token(self, name: str) -> None:
        clients: dict[str, Any] = {
            "trakt_tokens.json": self.trakt,
            "data/simkl_tokens.json": self.simkl,
            "data/anilist_tokens.json": self.anilist,
            "data/mal_tokens.json": self.mal,
        }
        client = clients[name]
        client.access_token = None
        if name == "trakt_tokens.json":
            self.trakt._tokens = None
            self.trakt.account_generation += 1
        elif name == "data/simkl_tokens.json":
            self.simkl.refresh_token = None
            self.simkl.account_generation += 1
        elif name == "data/mal_tokens.json":
            self.mal.refresh_token = None
        client.load_tokens()
        if not client.is_authenticated():
            raise RuntimeError("Restored tracker credentials could not be loaded.")

    async def reload_restored_state(self, restored: set[str]) -> None:
        """Reload each affected service even when an independent reload fails."""
        failures: list[Exception] = []

        def reload(label: str, action: Callable[[], object]) -> bool:
            try:
                action()
            except Exception as exc:
                failures.append(exc)
                self.logger.error("Could not reload restored %s (%s).", label, type(exc).__name__)
                return False
            return True

        def reload_provenance() -> None:
            self.cross_tracker_sync._provenance = self.cross_tracker_sync._load_provenance()

        def reload_watch_lists() -> None:
            self.watch_list_mgr._document = self.watch_list_mgr._load()

        def reload_stats() -> None:
            loaded = self.load_scrobble_stats()
            self.scrobble_stats.clear()
            self.scrobble_stats.update(loaded)

        settings_changed = "data/settings.json" in restored
        accounts_changed = "data/dashboard_accounts.json" in restored
        household_rules_changed = "data/household_rules.json" in restored
        credentials_changed = any(backup_category(name) == "tracker credentials" for name in restored)
        connections_changed = settings_changed or credentials_changed or accounts_changed or household_rules_changed
        if connections_changed:
            self.cross_tracker_sync._clear_scan()
            self.reverse_sync_mgr._scan_generation += 1
            self.reverse_sync_mgr._last_diff = []

        affected_state: dict[str, Callable[[], object]] = {
            "data/dashboard_accounts.json": self.dashboard_auth_mgr.reload_accounts,
            "data/cowatch_shows.json": self.cowatch_mgr._load_shows,
            "data/cowatch_devices.json": self.cowatch_mgr._load_devices,
            "data/cowatch_settings.json": self.cowatch_mgr._load_settings,
            "data/household_rules.json": self.household_mgr._load_rules,
            "data/automation_rules.json": self.automation_rules_mgr._load,
            "data/cross_sync_provenance.json": reload_provenance,
            "data/watch_lists.json": reload_watch_lists,
            "data/stats.json": reload_stats,
            "data/events.json": self.reload_recent_events_in_place,
        }
        if self.match_override_mgr is not None:
            affected_state["data/match_overrides.json"] = self.match_override_mgr.reload
        for name, callback in affected_state.items():
            if name in restored:
                reload(name, callback)
        if settings_changed and reload("settings", self.reload_restore_settings):
            reload("tracker configuration", self.reload_restore_tracker_configuration)
            reload("server reconciliation", self.reload_restore_reconciliation)
            reload("acquisition", self.reload_restore_acquisition)
            reload("logging", lambda: self.log_mgr.reconfigure_archive(**self.settings_mgr.get_log_archive_settings()))
            if self.backup_schedule_config_updated is not None:
                self.backup_schedule_config_updated.set()
            if self.session_polling_config_updated is not None:
                self.session_polling_config_updated.set()
            if self.arr_watchlist_config_updated is not None:
                self.arr_watchlist_config_updated.set()
            if self.cloud_sync_config_updated is not None:
                self.cloud_sync_config_updated.set()
            if self.on_max_event_history_changed is not None:
                self.on_max_event_history_changed()
        for name in PRIMARY_TOKENS.keys() & restored:
            reload(name, partial(self.reload_restore_token, name))

        if connections_changed:

            def refresh_token_inventory() -> None:
                known_usernames = [account["username"] for account in self.dashboard_auth_mgr.list_accounts()]
                known_usernames.extend(target for rule in self.household_mgr.get_rules() for target in rule["targets"])
                self.user_mgr.migrate_legacy_token_files(known_usernames, evict_cached=False)

            reload("named tracker token inventory", refresh_token_inventory)
            try:
                await self.user_mgr.close_all(exclude=(self.trakt, self.simkl, self.anilist, self.mal), invalidate=True)
            except Exception as exc:
                failures.append(exc)
        if failures:
            raise RuntimeError("One or more restored services could not reload.") from failures[0]

    async def apply_restore(self, files: dict[str, bytes], targets: dict[str, Path], digest: str) -> dict[str, Any]:
        if self.incognito_mgr.global_status().coverage == "unavailable":
            raise HTTPException(status_code=503, detail="Incognito protection is unavailable for restore.")
        if (
            "data/events.json" in files
            and self.event_store is not None
            and self.event_store.future_schema_version is not None
        ):
            raise HTTPException(
                status_code=409,
                detail="Events database uses a newer schema version and cannot be restored by this version.",
            )

        restored: list[str] = []
        includes_logs = any(backup_category(name) == "log archives" for name in files)
        changes_destinations = any(
            backup_category(name) == "tracker credentials"
            or name in {"data/settings.json", "data/dashboard_accounts.json", "data/household_rules.json"}
            for name in files
        )
        try:
            # Merge protection first. A newer local hold must survive an older backup or a later write failure.
            if "data/incognito.db" in files:
                session_keys = self.incognito_mgr.store.restore_snapshot(files["data/incognito.db"])
                restored.append("data/incognito.db")
            else:
                self.incognito_mgr.mark_restore_incomplete()
                session_keys = {}
            try:
                invalidated_snapshot = self.cloud_sync_mgr.invalidate_diary_snapshot(mark_pending=True)
            except OSError as exc:
                raise HTTPException(
                    status_code=503,
                    detail="Incognito protection was updated. The app-managed Letterboxd CSV could not be removed.",
                ) from exc
            if invalidated_snapshot:
                self.set_diary_snapshot_expiry(None)
            if "data/queue.db" in files or changes_destinations:
                self.queue_mgr.require_idle_for_restore()
            if changes_destinations:
                self.queue_mgr.hold_claims_until_restored(digest)
            archive_lock = self.log_mgr.archive_handler.lock
            with archive_lock if includes_logs and archive_lock is not None else nullcontext():
                if includes_logs and self.log_mgr.archive_handler.stream:
                    self.log_mgr.archive_handler.flush()
                    self.log_mgr.archive_handler.stream.close()
                    self.log_mgr.archive_handler.stream = None
                for name, payload in files.items():
                    if name in {"data/queue.db", "data/incognito.db"}:
                        continue
                    if name == "data/letterboxd_diary.json":
                        self.letterboxd.restore_entries(json.loads(payload))
                    else:
                        if name == "data/events.json":
                            payload = visible_activity_json(payload, session_keys=session_keys)
                            self.write_restored_file_fn(targets[name], payload)
                            if self.event_store is not None:
                                self.event_store.restore_from_json_bytes(payload)
                        else:
                            if backup_category(name) == "log archives":
                                payload = b"".join(visible_log_lines(io.BytesIO(payload)))
                            self.write_restored_file_fn(targets[name], payload)
                    restored.append(name)
        except HTTPException:
            raise
        except QueueRestoreBusy as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except Exception as exc:
            self.logger.error("Backup restore did not complete (%s).", type(exc).__name__)
            raise HTTPException(
                status_code=503,
                detail="Restore did not complete. Earlier changes and Incognito protection may be active.",
            ) from exc
        finally:
            try:
                await self.reload_restored_state(set(restored))
            except Exception as exc:
                self.logger.error("Could not refresh restored state (%s).", type(exc).__name__)
                raise HTTPException(
                    status_code=503, detail="Some restored state could not be reloaded. Restart before resuming sync."
                ) from exc
        if "data/queue.db" in files:
            try:
                self.queue_mgr.restore_snapshot(files["data/queue.db"])
                restored.append("data/queue.db")
            except QueueRestoreBusy as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
                raise HTTPException(
                    status_code=503, detail="Could not finish restoring the queue. Retry the same backup."
                ) from exc
        if changes_destinations:
            try:
                self.queue_mgr.finish_restore_hold()
            except OSError as exc:
                raise HTTPException(
                    status_code=503, detail="Could not release the queue restore hold. Retry the same backup."
                ) from exc
        try:
            self.refresh_diary_snapshot(existing_only=not invalidated_snapshot, invalidate_existing=True)
        except OSError as exc:
            raise HTTPException(
                status_code=503,
                detail="Backup was restored. The app-managed Letterboxd CSV could not be refreshed.",
            ) from exc
        return {"status": "success", "restored": restored}

    async def execute_restore_workflow(
        self, files: dict[str, bytes], targets: dict[str, Path], digest: str
    ) -> dict[str, Any]:
        """Run restore under synchronization and queue-claim locks."""
        if self.cloud_sync_mgr.sync_mutex.locked() or any(
            manager._is_scanning or manager._is_syncing for manager in (self.reverse_sync_mgr, self.cross_tracker_sync)
        ):
            raise HTTPException(
                status_code=409, detail="Reconciliation is in progress. Retry restore once it finishes."
            )
        async with self.cloud_sync_mgr.sync_mutex:
            with self.queue_mgr.pause_claims_for_restore():
                try:
                    self.queue_mgr.require_matching_restore(digest)
                except QueueRestoreBusy as exc:
                    raise HTTPException(status_code=409, detail=str(exc)) from exc
                return await self.apply_restore(files, targets, digest)
