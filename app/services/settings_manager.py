import logging
import re
import threading
from copy import deepcopy
from functools import lru_cache
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.config import Config, parse_daily_time
from app.services.connection_target import ConnectionTargetError, same_destination
from app.services.eligibility import media_file_path
from app.services.list_sources import ALLOWED_SOURCE_TYPES, ListSourceError, validate_mdblist_url
from app.services.persistence_guard import persisted_mutation
from app.services.settings_defaults import (
    default_arr,
    default_backup_schedule,
    default_credentials,
    default_keep_safe,
    default_notifications,
    default_post_watch_hygiene,
    default_primary_tracker,
    default_reconciliation,
    default_rules,
    default_servers,
    default_session_polling,
)
from app.services.settings_domains import (
    ALLOWED_PRIMARY_TRACKERS,
    ARR_WATCHLIST_INTERVAL_MAX,
    BACKUP_RETENTION_MAX,
    BACKUP_RETENTION_MIN,
    BACKUP_SCHEDULE_INTERVAL_MAX_HOURS,
    BACKUP_SCHEDULE_INTERVAL_MIN_HOURS,
    CLOUD_SYNC_INTERVAL_MAX_HOURS,
    MAX_EVENT_HISTORY_MAX,
    MAX_EVENT_HISTORY_MIN,
    NOTIFICATION_CHANNELS,
    SESSION_POLLING_INTERVAL_MAX_SECONDS,
    SESSION_POLLING_INTERVAL_MIN_SECONDS,
    AcquisitionPatch,
    MediaRules,
    ReconciliationPatch,
    notification_fields,
    toggle_settings,
    validate_credential,
    validate_fields,
    validate_toggle,
)
from app.services.settings_migration import migrate_settings
from app.services.url_resolver import normalize_external_url

logger = logging.getLogger("settings_manager")


class SettingsManager:
    """Manages persistent dynamic enablement settings for media servers and trackers."""

    SCHEMA_VERSION = 1

    def __init__(
        self,
        config: type[Config] = Config,
        settings_file: Path | None = None,
        data_dir: Path | None = None,
        *,
        crypto: Any = None,
    ):
        self._crypto = crypto
        self._lock = threading.RLock()
        self.config = config
        self.settings_file: Path = settings_file or config.SETTINGS_FILE
        self.data_dir: Path = (
            data_dir
            if data_dir is not None
            else getattr(config, "DATA_DIR", getattr(config, "BASE_DIR", Path(".")) / "data")
        )
        log_archive_defaults = self.config.normalize_log_archive_settings(
            getattr(self.config, "LOG_ARCHIVE_MAX_BYTES", 10_485_760),
            getattr(self.config, "LOG_ARCHIVE_BACKUP_COUNT", 5),
        )
        self._settings: dict[str, Any] = {
            "schema_version": self.SCHEMA_VERSION,
            "servers": default_servers(self.config, self.data_dir),
            "trackers": {
                "trakt": True,
                "simkl": True,
                "anilist": True,
                "mal": True,
                "tmdb": True,
                "letterboxd": getattr(config, "LETTERBOXD_ENABLED", True),
            },
            "credentials": default_credentials(self.config),
            "letterboxd_local_diary": False,
            "reconciliation": default_reconciliation(self.config),
            "arr": default_arr(self.config),
            "rules": default_rules(self.config),
            "notifications": {},
            "backup_schedule": default_backup_schedule(self.config),
            "keep_safe": default_keep_safe(self.config),
            "session_polling": default_session_polling(self.config),
            "logs": log_archive_defaults,
            "multi_server_mirroring": bool(getattr(self.config, "MULTI_SERVER_MIRRORING", False)),
            "external_url": "",
            "sync_collection": None,
            "primary_tracker": default_primary_tracker(self.config),
            "post_watch_hygiene": default_post_watch_hygiene(self.config),
            "up_next_hidden_shows": [],
            "up_next_notified_drops": [],
        }
        self._startup_defaults = deepcopy(self._settings)
        self._loaded_schema_version: int | None = self.SCHEMA_VERSION
        self._future_schema_version: int | None = None
        self._load_settings()

    @property
    def crypto(self) -> Any:
        if self._crypto is not None:
            return self._crypto
        from app.services.crypto_manager import crypto_mgr

        return crypto_mgr

    def _load_settings(self) -> None:
        """Load a legacy or current snapshot over the app's startup defaults."""
        with self._lock:
            if not self.settings_file.exists():
                return
            try:
                data = self.crypto.read_secure_json(self.settings_file)
                if not isinstance(data, dict):
                    raise ValueError("Settings document must be an object.")
                state, version = migrate_settings(
                    data,
                    self._startup_defaults,
                    default_notifications(self.config),
                    self.config.normalize_log_archive_settings,
                )
                self._loaded_schema_version = version
                self._future_schema_version = version if version is not None and version > self.SCHEMA_VERSION else None
                self._settings = state
            except Exception:
                self._loaded_schema_version = None
                logger.error("Could not read the settings document; keeping the active settings.")

    def _save_settings(self) -> None:
        """Persists current runtime settings to disk atomically."""
        if self._future_schema_version is not None:
            raise RuntimeError("Settings were written by a newer schema; refusing to overwrite them with this version.")
        if getattr(self, "_mutation_depth", 0) > 1:
            return
        try:
            self._settings["schema_version"] = self.SCHEMA_VERSION
            self.crypto.write_secure_json(self.settings_file, self._settings)
            self._loaded_schema_version = self.SCHEMA_VERSION
        except Exception:
            logger.error("Could not save the settings document.")
            raise

    def is_multi_server_mirroring_enabled(self) -> bool:
        """Checks if real-time multi-server watched status mirroring is enabled."""
        return bool(self._settings.get("multi_server_mirroring", False))

    def get_external_url_override(self) -> str:
        """Return the administrator supplied external URL override, if any."""
        return str(self._settings.get("external_url", "") or "")

    def get_sync_collection_override(self) -> bool | None:
        """Return the administrator supplied collection sync override, if any."""
        with self._lock:
            val = self._settings.get("sync_collection")
            return val if type(val) is bool else None

    def is_sync_collection_enabled(self) -> bool:
        """Return whether automatic Trakt collection adds are enabled."""
        return bool(self.get_sync_collection_info()["effective"])

    def get_sync_collection_info(self) -> dict[str, Any]:
        """Return effective collection sync setting and source metadata."""
        with self._lock:
            val = self._settings.get("sync_collection")
            override = val if type(val) is bool else None
            env_val = bool(getattr(self.config, "SYNC_COLLECTION", True))
            return {
                "override": override,
                "environment": env_val,
                "effective": env_val if override is None else override,
                "source": "dashboard" if override is not None else "environment",
            }

    def get_collection_disabled_reason(self) -> tuple[str, str]:
        """Return API/log reason and trace step detail when collection sync is disabled."""
        if self.get_sync_collection_info().get("source") == "dashboard":
            return (
                "Collection sync is disabled in dashboard settings",
                "Collection sync disabled in dashboard settings",
            )
        return (
            "Collection sync is disabled (SYNC_COLLECTION=false)",
            "Collection sync disabled (SYNC_COLLECTION=false)",
        )

    def is_collection_notification_enabled(self) -> bool:
        """Return whether collection import notifications are enabled."""
        return bool(
            self.get_notifications(mask=False).get(
                "notify_on_collection",
                getattr(self.config, "NOTIFY_ON_COLLECTION", True),
            )
        )

    @persisted_mutation("_settings", RuntimeError)
    def set_sync_collection(self, enabled: bool | None) -> dict[str, Any]:
        """Set or clear the dashboard override for automatic collection adds."""
        if enabled is not None and type(enabled) is not bool:
            raise ValueError("sync_collection must be a boolean or null.")
        self._settings["sync_collection"] = enabled
        self._save_settings()
        info = self.get_sync_collection_info()
        logger.info(
            "Collection sync setting updated: effective=%s (source=%s)",
            info["effective"],
            info["source"],
        )
        return self.get_all_settings()

    @persisted_mutation("_settings", RuntimeError)
    def set_multi_server_mirroring(self, enabled: bool) -> dict[str, Any]:
        """Enables or disables real-time multi-server watched status mirroring."""
        self._settings["multi_server_mirroring"] = bool(enabled)
        self._save_settings()
        logger.info(f"Multi-server mirroring setting updated to: {enabled}")
        return self.get_all_settings()

    def is_server_enabled(self, server: str) -> bool:
        """Checks if ingestion for the given media server is currently active."""
        key = str(server).strip().lower()
        return bool(self._settings["servers"].get(key, True))

    @persisted_mutation("_settings", RuntimeError)
    def set_server_enabled(self, server: str, enabled: bool) -> dict[str, Any]:
        """Updates enablement state for a media server and saves to disk."""
        key = str(server).strip().lower()
        self._settings["servers"][key] = bool(enabled)
        self._save_settings()
        logger.info(f"Server '{key}' ingestion setting updated to: {enabled}")
        return self.get_all_settings()

    def is_tracker_enabled(self, tracker: str) -> bool:
        """Return the saved enablement preference independently of configuration."""
        key = str(tracker).strip().lower()
        if key in ("myanimelist", "mal"):
            key = "mal"
        return bool(self._settings["trackers"].get(key, True))

    def is_letterboxd_local_diary_enabled(self) -> bool:
        return bool(self._settings["letterboxd_local_diary"])

    @persisted_mutation("_settings", RuntimeError)
    def set_tracker_enabled(self, tracker: str, enabled: bool) -> dict[str, Any]:
        """Updates enablement state for a tracker and saves to disk."""
        key = str(tracker).strip().lower()
        if key in ("myanimelist", "mal"):
            key = "mal"
        self._settings["trackers"][key] = bool(enabled)
        self._save_settings()
        logger.info(f"Tracker '{key}' sync setting updated to: {enabled}")
        return self.get_all_settings()

    def get_reconciliation_settings(self, mask_token: bool = True) -> dict[str, Any]:
        """Returns reconciliation settings dictionary with optional token masking."""
        recon = dict(self._settings["reconciliation"])
        raw_plex_token = recon.get("plex_token", "") or ""
        raw_jf_token = recon.get("jellyfin_token", "") or ""
        raw_emby_token = recon.get("emby_token", "") or ""

        recon["has_plex_token"] = bool(raw_plex_token)
        recon["is_plex_token_set"] = bool(raw_plex_token)
        recon["has_jellyfin_token"] = bool(raw_jf_token)
        recon["is_jellyfin_token_set"] = bool(raw_jf_token)
        recon["has_emby_token"] = bool(raw_emby_token)
        recon["is_emby_token_set"] = bool(raw_emby_token)

        # Backwards compatibility flags
        active_srv = recon.get("server_type", "plex")
        active_token = (
            raw_jf_token if active_srv == "jellyfin" else raw_emby_token if active_srv == "emby" else raw_plex_token
        )
        recon["is_token_set"] = bool(active_token or raw_plex_token)
        recon["has_token"] = bool(active_token or raw_plex_token)

        def _mask(tok: str) -> str:
            if not tok:
                return ""
            return "••••••••" + (tok[-4:] if len(tok) >= 4 else "")

        recon["masked_plex_token"] = _mask(raw_plex_token)
        recon["masked_jellyfin_token"] = _mask(raw_jf_token)
        recon["masked_emby_token"] = _mask(raw_emby_token)
        recon["masked_token"] = recon["masked_plex_token"]

        if mask_token:
            recon["plex_token"] = recon["masked_plex_token"]
            recon["jellyfin_token"] = recon["masked_jellyfin_token"]
            recon["emby_token"] = recon["masked_emby_token"]

        return recon

    @persisted_mutation("_settings", RuntimeError)
    def update_reconciliation_settings(self, data: dict[str, Any]) -> dict[str, Any]:
        """Updates reconciliation settings and persists to disk."""
        infer_enabled = "enabled" not in data
        data = validate_fields(ReconciliationPatch, data)
        recon = self._settings["reconciliation"]
        for server in ("plex", "jellyfin", "emby"):
            self._require_destination_credential(
                recon,
                data,
                f"{server}_url",
                f"{server}_token",
                clear=server == "plex" and bool(data.get("clear_token")),
            )
        for k in (
            "enabled",
            "server_type",
            "plex_url",
            "jellyfin_url",
            "jellyfin_user_id",
            "emby_url",
            "emby_user_id",
            "interval_minutes",
            "sync_on_startup",
            "sync_ratings",
            "direction_default",
        ):
            if k in data:
                value = data[k]
                if k == "interval_minutes":
                    value = max(0, value)
                elif isinstance(value, str):
                    value = value.strip()
                    if k in ("plex_url", "jellyfin_url", "emby_url"):
                        value = value.rstrip("/")
                recon[k] = value

        for server in ("plex", "jellyfin", "emby"):
            key = f"{server}_token"
            if data.get(f"clear_{key}") or (server == "plex" and data.get("clear_token")):
                recon[key] = ""
            elif key in data:
                token = data[key].strip()
                if token and not token.startswith(("••••", "●●●●")):
                    recon[key] = token

        if infer_enabled:
            recon["enabled"] = bool(
                (recon.get("plex_url") and recon.get("plex_token"))
                or (recon.get("jellyfin_url") and recon.get("jellyfin_token"))
                or (recon.get("emby_url") and recon.get("emby_token"))
            )

        self._save_settings()
        logger.info("Reconciliation settings saved to disk.")
        return self.get_reconciliation_settings(mask_token=True)

    @staticmethod
    def _mask_val(val: str) -> str:
        if not val:
            return ""
        return "••••••••" + (val[-4:] if len(val) >= 4 else "")

    @staticmethod
    def _is_masked(val: Any) -> bool:
        if val is None:
            return False
        s = str(val).strip()
        return s.startswith("••••") or s.startswith("●●●●") or "••••" in s

    def _require_destination_credential(
        self,
        current: dict[str, Any],
        patch: dict[str, Any],
        url_key: str,
        credential_key: str,
        *,
        clear: bool = False,
        allow_empty_credential: bool = False,
    ) -> None:
        if url_key not in patch or not current.get(credential_key):
            return
        if same_destination(patch[url_key], current.get(url_key) or ""):
            return
        if clear or patch.get(f"clear_{credential_key}"):
            return
        if credential_key in patch and not self._is_masked(patch[credential_key]):
            if allow_empty_credential or patch[credential_key].strip():
                return
        raise ConnectionTargetError(f"Re-enter or clear {credential_key} before changing {url_key}.")

    def get_tracker_credentials(self, tracker: str, mask: bool = True) -> dict[str, Any]:
        """Returns credentials dictionary for the requested tracker with optional masking."""
        trk = str(tracker).strip().lower()
        if trk in ("myanimelist", "mal"):
            trk = "mal"
        defaults = default_credentials(self.config).get(trk, {})
        current = self._settings["credentials"].get(trk, {})

        keys = set(list(defaults.keys()) + list(current.keys()))
        if trk in ("trakt", "simkl", "anilist", "mal"):
            keys.update(["client_id", "client_secret"])

        result: dict[str, Any] = {}
        for field in keys:
            val = current.get(field) if current.get(field) is not None else defaults.get(field, "")
            val_str = str(val or "").strip()
            is_secret = any(s in field.lower() for s in ("secret", "token", "password", "key", "session_id"))
            if is_secret:
                masked = self._mask_val(val_str)
                result[field] = masked if mask else val_str
                result[f"masked_{field}"] = masked
                result[f"has_{field}"] = bool(val_str)
            else:
                result[field] = val_str
                result[f"has_{field}"] = bool(val_str)

        if "client_id" in result:
            result.setdefault("has_client_id", bool(result.get("client_id")))
        if "client_secret" in result:
            raw_sec = str(current.get("client_secret") or defaults.get("client_secret") or "")
            result.setdefault("has_client_secret", bool(raw_sec))
            result.setdefault("masked_client_secret", self._mask_val(raw_sec))

        return result

    @persisted_mutation("_settings", RuntimeError)
    def update_tracker_credentials(self, tracker: str, data: dict[str, Any]) -> dict[str, Any]:
        """Update tracker credentials and persist to disk."""
        trk = str(tracker).strip().lower()
        if trk in ("myanimelist", "mal"):
            trk = "mal"
        current = self._settings["credentials"].setdefault(trk, {})

        for k, v in data.items():
            if k.startswith("clear_"):
                if validate_toggle(v) is True:
                    current[k[len("clear_") :]] = ""
            else:
                val = validate_credential(v)
                if val is not None and not self._is_masked(val):
                    current[k] = val

        self._save_settings()
        logger.info(f"Updated tracker credentials for '{trk}'")
        return self.get_tracker_credentials(trk, mask=True)

    def get_arr_settings(self, mask: bool = True) -> dict[str, Any]:
        """Returns *Arr configuration dictionary with optional token masking."""
        defaults = default_arr(self.config)
        current = self._settings["arr"]
        res = dict(defaults)
        res.update(current)
        if "watchlist_interval_seconds" not in res or res["watchlist_interval_seconds"] is None:
            try:
                raw_wl = int(getattr(self.config, "ARR_WATCHLIST_INTERVAL", 0) or 0)
            except (TypeError, ValueError):
                raw_wl = 0
            res["watchlist_interval_seconds"] = max(0, min(ARR_WATCHLIST_INTERVAL_MAX, raw_wl))

        raw_sonarr_key = str(res.get("sonarr_api_key", "") or "")
        raw_radarr_key = str(res.get("radarr_api_key", "") or "")
        raw_overseerr_key = str(res.get("overseerr_api_key", "") or "")

        res["has_sonarr_key"] = bool(raw_sonarr_key)
        res["has_radarr_key"] = bool(raw_radarr_key)
        res["has_overseerr_key"] = bool(raw_overseerr_key)
        res["masked_sonarr_key"] = self._mask_val(raw_sonarr_key)
        res["masked_radarr_key"] = self._mask_val(raw_radarr_key)
        res["masked_overseerr_key"] = self._mask_val(raw_overseerr_key)

        if mask:
            res["sonarr_api_key"] = res["masked_sonarr_key"]
            res["radarr_api_key"] = res["masked_radarr_key"]
            res["overseerr_api_key"] = res["masked_overseerr_key"]

        return res

    def is_overseerr_enabled(self) -> bool:
        """Return True if Overseerr / Jellyseerr request bridge is enabled."""
        arr = self._settings.get("arr", {})
        return bool(arr.get("overseerr_enabled", getattr(self.config, "OVERSEERR_ENABLED", False)))

    def is_watch_lists_auto_remove_on_finish_enabled(self) -> bool:
        """Return global default for removing finished movies & ended shows from Watch Lists."""
        arr = self._settings.get("arr", {})
        return bool(
            arr.get(
                "watch_lists_auto_remove_on_finish", getattr(self.config, "WATCH_LISTS_AUTO_REMOVE_ON_FINISH", False)
            )
        )

    def is_watch_lists_auto_remove_on_arr_delete_enabled(self) -> bool:
        """Return global default for removing Watch List items when deleted in Sonarr/Radarr."""
        arr = self._settings.get("arr", {})
        return bool(
            arr.get(
                "watch_lists_auto_remove_on_arr_delete",
                getattr(self.config, "WATCH_LISTS_AUTO_REMOVE_ON_ARR_DELETE", False),
            )
        )

    @persisted_mutation("_settings", RuntimeError)
    def set_overseerr_enabled(self, enabled: bool) -> None:
        """Enable or disable Overseerr / Jellyseerr request routing."""
        arr = self._settings["arr"]
        arr["overseerr_enabled"] = bool(enabled)
        self._save_settings()

    @persisted_mutation("_settings", RuntimeError)
    def update_arr_settings(self, data: dict[str, Any]) -> dict[str, Any]:
        """Updates *Arr automation settings and persists to disk."""
        patch = validate_fields(AcquisitionPatch, data)
        for key in (
            "sonarr_quality_profile_id",
            "radarr_quality_profile_id",
            "sonarr_root_folder",
            "radarr_root_folder",
        ):
            if key in data and (data[key] is None or (isinstance(data[key], str) and not data[key].strip())):
                patch[key] = None
        data = patch
        arr = self._settings["arr"]
        for provider in ("sonarr", "radarr", "overseerr"):
            self._require_destination_credential(
                arr,
                data,
                f"{provider}_url",
                f"{provider}_api_key",
                allow_empty_credential=True,
            )
        for k in (
            "sonarr_url",
            "radarr_url",
            "overseerr_url",
            "overseerr_enabled",
            "auto_add_from_watchlist",
            "watch_lists_auto_remove_on_finish",
            "watch_lists_auto_remove_on_arr_delete",
            "search_on_add",
            "watchlist_interval_seconds",
            "sonarr_quality_profile_id",
            "sonarr_root_folder",
            "radarr_quality_profile_id",
            "radarr_root_folder",
        ):
            if k in data:
                value = data[k]
                if k == "watchlist_interval_seconds":
                    value = max(0, min(ARR_WATCHLIST_INTERVAL_MAX, int(value)))
                elif isinstance(value, str):
                    value = value.strip()
                    if k in ("sonarr_url", "radarr_url", "overseerr_url"):
                        value = value.rstrip("/")
                arr[k] = value

        for provider in ("sonarr", "radarr", "overseerr"):
            key = f"{provider}_api_key"
            if data.get(f"clear_{key}"):
                arr[key] = ""
            elif key in data and not self._is_masked(data[key]):
                arr[key] = data[key].strip()

        self._save_settings()
        logger.info("*Arr settings saved to disk.")
        return self.get_arr_settings(mask=True)

    def get_arr_list_sources(self) -> list[dict[str, Any]]:
        """Return configured Content Bridge list sources (empty means default Trakt Watchlist)."""
        with self._lock:
            raw = self._settings.get("arr", {}).get("list_sources")
            if not isinstance(raw, list):
                return []
            return [deepcopy(item) for item in raw if isinstance(item, dict)]

    @persisted_mutation("_settings", RuntimeError)
    def upsert_arr_list_source(self, raw: dict[str, Any], *, resolve_dns: bool = True) -> list[dict[str, Any]]:
        """Create or update a Content Bridge list source."""
        from app.services.list_sources import ListSourceError, normalize_list_source

        normalized = normalize_list_source(raw, resolve_dns=resolve_dns)
        arr = self._settings.setdefault("arr", {})
        existing = arr.get("list_sources")
        sources = [deepcopy(item) for item in existing if isinstance(item, dict)] if isinstance(existing, list) else []
        for idx, entry in enumerate(sources):
            if entry.get("id") == normalized["id"]:
                sources[idx] = normalized
                break
        else:
            if len(sources) >= 50:
                raise ListSourceError("Maximum of 50 Content Bridge list sources allowed.")
            sources.append(normalized)
        arr["list_sources"] = sources
        self._save_settings()
        logger.info("Content Bridge list source saved (%s).", normalized["source_type"])
        return [deepcopy(item) for item in sources]

    @persisted_mutation("_settings", RuntimeError)
    def delete_arr_list_source(self, source_id: str) -> bool:
        """Delete a Content Bridge list source by ID."""
        target = str(source_id or "").strip()
        arr = self._settings.setdefault("arr", {})
        existing = arr.get("list_sources")
        if not isinstance(existing, list):
            return False
        kept = [item for item in existing if isinstance(item, dict) and item.get("id") != target]
        if len(kept) == len(existing):
            return False
        arr["list_sources"] = kept
        self._save_settings()
        logger.info("Content Bridge list source removed.")
        return True

    def get_custom_notifications(self) -> dict[str, Any]:
        """Returns explicitly customized notification overrides."""
        raw = deepcopy(self._settings["notifications"])
        return dict(raw) if isinstance(raw, dict) else {}

    def get_notifications(self, mask: bool = True) -> dict[str, Any]:
        """Returns the current notifications settings with optional credential masking."""
        res: dict[str, Any] = dict(default_notifications(self.config))
        custom = self.get_custom_notifications()
        custom_fa = custom.pop("failure_alerts", None) if isinstance(custom.get("failure_alerts"), dict) else None
        res.update(custom)
        if custom_fa is not None:
            merged_fa = deepcopy(res.get("failure_alerts", {}))
            if isinstance(custom_fa.get("categories"), dict):
                merged_fa.setdefault("categories", {}).update(custom_fa["categories"])
            if isinstance(custom_fa.get("tracker_overrides"), dict):
                merged_fa.setdefault("tracker_overrides", {}).update(custom_fa["tracker_overrides"])
            for flag in ("transient_retry_alerts", "incident_reminder_24h", "incident_recovery_alerts"):
                if flag in custom_fa:
                    merged_fa[flag] = custom_fa[flag]
            res["failure_alerts"] = merged_fa
        if mask:
            res["discord_webhook_url"] = self._mask_val(res.get("discord_webhook_url", ""))
            res["telegram_bot_token"] = self._mask_val(res.get("telegram_bot_token", ""))
            res["ntfy_auth_token"] = self._mask_val(res.get("ntfy_auth_token", ""))
            res["pushover_user_key"] = self._mask_val(res.get("pushover_user_key", ""))
            res["pushover_api_token"] = self._mask_val(res.get("pushover_api_token", ""))
            res["gotify_token"] = self._mask_val(res.get("gotify_token", ""))
            res["matrix_access_token"] = self._mask_val(res.get("matrix_access_token", ""))
        return res

    @persisted_mutation("_settings", RuntimeError)
    def update_notifications(self, updates: dict[str, Any]) -> dict[str, Any]:
        """Updates notifications settings and persists to disk."""
        updates = notification_fields(updates)
        current = self.get_notifications(mask=False)
        for url_key, credential_key in (
            ("ntfy_url", "ntfy_auth_token"),
            ("gotify_url", "gotify_token"),
            ("matrix_homeserver_url", "matrix_access_token"),
        ):
            self._require_destination_credential(current, updates, url_key, credential_key, allow_empty_credential=True)
        masked_keys = {
            "discord_webhook_url",
            "telegram_bot_token",
            "ntfy_auth_token",
            "pushover_user_key",
            "pushover_api_token",
            "gotify_token",
            "matrix_access_token",
        }
        custom = dict(self._settings["notifications"])
        for key, value in updates.items():
            if key == "notification_routes":
                routes = self.get_notifications(mask=False)["notification_routes"]
                allowed_profiles = set(self.get_allowed_users())
                for event, patch in value.items():
                    route = routes[event] | patch
                    route["destinations"] = list(
                        dict.fromkeys(channel for channel in route["destinations"] if channel in NOTIFICATION_CHANNELS)
                    )
                    route["profiles"] = list(
                        dict.fromkeys(profile for profile in route["profiles"] if profile in allowed_profiles)
                    )
                    routes[event] = route
                custom[key] = routes
            elif key == "failure_alerts" and isinstance(value, dict):
                fa = deepcopy(self.get_notifications(mask=False).get("failure_alerts", {}))
                if isinstance(value.get("categories"), dict):
                    fa.setdefault("categories", {}).update(value["categories"])
                if isinstance(value.get("tracker_overrides"), dict):
                    fa.setdefault("tracker_overrides", {}).update(value["tracker_overrides"])
                for flag in ("transient_retry_alerts", "incident_reminder_24h", "incident_recovery_alerts"):
                    if flag in value:
                        fa[flag] = value[flag]
                custom[key] = fa
            elif key == "queue_stalled_pending_minutes":
                if isinstance(value, bool) or isinstance(value, float):
                    raise ValueError("queue_stalled_pending_minutes must be an integer.")
                try:
                    custom[key] = max(1, int(value))
                except (TypeError, ValueError) as exc:
                    raise ValueError("queue_stalled_pending_minutes must be an integer.") from exc
            elif key == "queue_safety_check_time":
                cleaned_time = str(value or "").strip()
                if not cleaned_time:
                    custom[key] = ""
                else:
                    parsed = parse_daily_time(cleaned_time)
                    if parsed is None:
                        raise ValueError("queue_safety_check_time must be in HH:MM 24-hour format.")
                    custom[key] = f"{parsed[0]:02d}:{parsed[1]:02d}"
            elif key == "queue_safety_check_timezone":
                cleaned_tz = str(value or "").strip()
                if not cleaned_tz:
                    custom[key] = "UTC"
                else:
                    try:
                        ZoneInfo(cleaned_tz)
                    except (ZoneInfoNotFoundError, ValueError) as exc:
                        raise ValueError(f"Invalid IANA timezone: '{cleaned_tz}'.") from exc
                    custom[key] = cleaned_tz
            elif key not in masked_keys or not self._is_masked(value):
                custom[key] = value.strip() if isinstance(value, str) else value
        self._settings["notifications"] = custom
        self._save_settings()
        logger.info("Notification settings saved to disk.")
        return self.get_notifications(mask=True)

    def is_weekly_digest_enabled(self) -> bool:
        """Return True if Weekly Activity Digest background scheduling is enabled."""
        notif = self._settings.get("notifications", {})
        return bool(notif.get("weekly_digest_enabled", getattr(self.config, "WEEKLY_DIGEST_ENABLED", False)))

    def get_rules_settings(self) -> dict[str, Any]:
        """Returns the current dynamic scrobble rules and filters configuration."""
        with self._lock:
            defaults = default_rules(self.config)
            stored = self._settings.get("rules")
            merged: dict[str, Any] = dict(defaults)
            if isinstance(stored, dict):
                merged.update(deepcopy(stored))
            if "scrobble_mode" not in merged or merged["scrobble_mode"] not in {"scrobble", "watched_only"}:
                raw_mode = str(getattr(self.config, "SCROBBLE_MODE", "scrobble") or "scrobble").strip().lower()
                merged["scrobble_mode"] = "watched_only" if raw_mode == "watched_only" else "scrobble"
            if "allowed_users" not in merged or not isinstance(merged["allowed_users"], list):
                merged["allowed_users"] = list(getattr(self.config, "PLEX_ALLOWED_USERS", []) or [])
            if "allowed_libraries" not in merged or not isinstance(merged["allowed_libraries"], list):
                merged["allowed_libraries"] = list(getattr(self.config, "ALLOWED_LIBRARIES", []) or [])
            return merged

    def get_scrobble_mode(self) -> str:
        """Return effective scrobble mode ('scrobble' or 'watched_only')."""
        raw = str(self.get_rules_settings().get("scrobble_mode") or "").strip().lower()
        return "watched_only" if raw == "watched_only" else "scrobble"

    def get_allowed_users(self) -> list[str]:
        """Return effective Plex allowed users list (empty = allow all)."""
        raw = self.get_rules_settings().get("allowed_users")
        if isinstance(raw, list):
            return [str(u).strip() for u in raw if str(u).strip()]
        return list(getattr(self.config, "PLEX_ALLOWED_USERS", []) or [])

    def get_allowed_libraries(self) -> list[str]:
        """Return effective allowed library sections list (empty = allow all)."""
        raw = self.get_rules_settings().get("allowed_libraries")
        if isinstance(raw, list):
            return [str(lib).strip() for lib in raw if str(lib).strip()]
        return list(getattr(self.config, "ALLOWED_LIBRARIES", []) or [])

    def get_anime_auto_detect(self) -> bool:
        """Return effective anime auto-detection toggle with .env fallback."""
        with self._lock:
            override = self._settings.get("anime_auto_detect")
            if type(override) is bool:
                return override
            return bool(getattr(self.config, "ANIME_AUTO_DETECT", True))

    def get_background_cloud_sync_interval_hours(self) -> int:
        """Return effective background cloud sync interval in hours (0 = disabled)."""
        with self._lock:
            override = self._settings.get("background_cloud_sync_interval_hours")
            if isinstance(override, int) and not isinstance(override, bool):
                return max(0, min(CLOUD_SYNC_INTERVAL_MAX_HOURS, override))
            try:
                raw = int(getattr(self.config, "BACKGROUND_CLOUD_SYNC_INTERVAL_HOURS", 24))
            except (TypeError, ValueError):
                raw = 24
            return max(0, min(CLOUD_SYNC_INTERVAL_MAX_HOURS, raw))

    def get_arr_watchlist_interval(self) -> int:
        """Return effective Trakt watchlist -> *Arr poll interval in seconds (0 = manual)."""
        with self._lock:
            stored = self._settings.get("arr", {}).get("watchlist_interval_seconds")
            if isinstance(stored, int) and not isinstance(stored, bool):
                return max(0, min(ARR_WATCHLIST_INTERVAL_MAX, stored))
        try:
            fallback = int(getattr(self.config, "ARR_WATCHLIST_INTERVAL", 0) or 0)
        except (TypeError, ValueError):
            fallback = 0
        return max(0, min(ARR_WATCHLIST_INTERVAL_MAX, fallback))

    def get_backup_retention_count(self) -> int:
        """Return effective local backup snapshot retention count (1..50)."""
        with self._lock:
            override = self._settings.get("backup_retention_count")
            if isinstance(override, int) and not isinstance(override, bool):
                return max(BACKUP_RETENTION_MIN, min(BACKUP_RETENTION_MAX, override))
            try:
                fallback = int(getattr(self.config, "BACKUP_RETENTION_COUNT", 5) or 5)
            except (TypeError, ValueError):
                fallback = 5
            return max(BACKUP_RETENTION_MIN, min(BACKUP_RETENTION_MAX, fallback))

    def get_max_event_history(self) -> int:
        """Return effective activity history retention cap (10..5000)."""
        with self._lock:
            override = self._settings.get("max_event_history")
            if isinstance(override, int) and not isinstance(override, bool):
                return max(MAX_EVENT_HISTORY_MIN, min(MAX_EVENT_HISTORY_MAX, override))
            try:
                fallback = int(getattr(self.config, "MAX_EVENT_HISTORY", 100) or 100)
            except (TypeError, ValueError):
                fallback = 100
            return max(MAX_EVENT_HISTORY_MIN, min(MAX_EVENT_HISTORY_MAX, fallback))

    def get_up_next_hidden_shows(self) -> list[str]:
        """Return show titles dismissed from the Up Next card."""
        with self._lock:
            raw = self._settings.get("up_next_hidden_shows")
            if not isinstance(raw, list):
                return []
            seen: set[str] = set()
            result: list[str] = []
            for item in raw:
                cleaned = str(item or "").strip()
                key = cleaned.lower()
                if cleaned and key not in seen:
                    seen.add(key)
                    result.append(cleaned)
            return result[:200]

    @persisted_mutation("_settings", RuntimeError)
    def hide_up_next_show(self, show_title: str) -> list[str]:
        """Add a show title to the Up Next hidden list and persist."""
        cleaned = str(show_title or "").strip()
        if not cleaned:
            raise ValueError("show_title is required")
        current = list(self._settings.get("up_next_hidden_shows") or [])
        lower = cleaned.lower()
        if not any(str(item or "").strip().lower() == lower for item in current):
            current.append(cleaned)
        self._settings["up_next_hidden_shows"] = current[:200]
        self._save_settings()
        return list(self._settings["up_next_hidden_shows"])

    @persisted_mutation("_settings", RuntimeError)
    def unhide_up_next_show(self, show_title: str) -> list[str]:
        """Remove a show title from the Up Next hidden list and persist."""
        lower = str(show_title or "").strip().lower()
        current = list(self._settings.get("up_next_hidden_shows") or [])
        updated = [str(item).strip() for item in current if str(item or "").strip().lower() != lower]
        self._settings["up_next_hidden_shows"] = updated[:200]
        self._save_settings()
        return list(updated[:200])

    def get_up_next_notified_drops(self) -> list[str]:
        """Return deduplicated drop keys already notified for upcoming alerts."""
        with self._lock:
            raw = self._settings.get("up_next_notified_drops")
            if not isinstance(raw, list):
                return []
            seen: set[str] = set()
            result: list[str] = []
            for item in raw:
                cleaned = str(item or "").strip()
                if cleaned and cleaned not in seen:
                    seen.add(cleaned)
                    result.append(cleaned)
            return result[-200:]

    @persisted_mutation("_settings", RuntimeError)
    def record_up_next_notified_drop(self, drop_key: str) -> list[str]:
        """Persist a notified upcoming drop key (bounded to last 200 entries)."""
        cleaned = str(drop_key or "").strip()
        if not cleaned:
            raise ValueError("drop_key is required")
        current = [
            str(item).strip()
            for item in (self._settings.get("up_next_notified_drops") or [])
            if str(item or "").strip()
        ]
        if cleaned not in current:
            current.append(cleaned)
        self._settings["up_next_notified_drops"] = current[-200:]
        self._save_settings()
        return list(self._settings["up_next_notified_drops"])

    def get_primary_tracker(self) -> str:
        """Return configured primary tracker preference ('auto' or a tracker key)."""
        with self._lock:
            val = str(self._settings.get("primary_tracker", "auto") or "auto").strip().lower()
            return val if val in ALLOWED_PRIMARY_TRACKERS else "auto"

    @persisted_mutation("_settings", RuntimeError)
    def set_primary_tracker(self, tracker: str) -> str:
        """Update and persist the primary tracker preference."""
        norm = str(tracker or "auto").strip().lower()
        if norm not in ALLOWED_PRIMARY_TRACKERS:
            raise ValueError(f"Unsupported primary tracker: {tracker}")
        self._settings["primary_tracker"] = norm
        self._save_settings()
        return norm

    def get_post_watch_hygiene_settings(self) -> dict[str, Any]:
        """Return opt-in post-watch *Arr hygiene settings."""
        with self._lock:
            defaults = default_post_watch_hygiene(self.config)
            current = self._settings.get("post_watch_hygiene")
            res: dict[str, Any] = dict(defaults)
            if isinstance(current, dict):
                for key in (
                    "unmonitor_radarr_on_watch",
                    "unmonitor_sonarr_ended_on_watch",
                    "radarr_watched_tag",
                    "sonarr_watched_tag",
                ):
                    if key in current and current[key] is not None:
                        res[key] = current[key]
            return res

    @persisted_mutation("_settings", RuntimeError)
    def update_post_watch_hygiene_settings(self, updates: dict[str, Any]) -> dict[str, Any]:
        """Validate, update, and persist opt-in post-watch *Arr hygiene settings."""
        from app.services.settings_domains import post_watch_hygiene_fields

        validated = post_watch_hygiene_fields(updates)
        current = self.get_post_watch_hygiene_settings()
        current.update(validated)
        self._settings["post_watch_hygiene"] = current
        self._save_settings()
        return dict(current)

    @persisted_mutation("_settings", RuntimeError)
    def update_rules_settings(self, data: dict[str, Any]) -> dict[str, Any]:
        """Updates dynamic scrobble rules and filters and persists to disk."""
        if "scrobble_mode" in data and data["scrobble_mode"] is not None:
            raw_mode = str(data["scrobble_mode"]).strip().lower()
            if raw_mode not in {"scrobble", "watched_only"}:
                raise ValueError("rules.scrobble_mode must be 'scrobble' or 'watched_only'.")
        reset_keys = {
            k for k in ("scrobble_mode", "allowed_users", "allowed_libraries") if k in data and data[k] is None
        }
        validated = validate_fields(MediaRules, data)
        rules = self._settings["rules"]
        for reset_key in reset_keys:
            rules.pop(reset_key, None)
        for key in ("scrobble_threshold", "movie_scrobble_threshold"):
            if key in validated:
                rules[key] = max(50, min(95, validated[key]))
        if "min_duration_seconds" in validated:
            rules["min_duration_seconds"] = max(0, validated["min_duration_seconds"])
        if "apply_min_duration_to_episodes" in validated:
            rules["apply_min_duration_to_episodes"] = validated["apply_min_duration_to_episodes"]
        if "scrobble_mode" in validated:
            rules["scrobble_mode"] = validated["scrobble_mode"]
        for list_key in ("allowed_users", "allowed_libraries"):
            if list_key in validated and isinstance(validated[list_key], (list, tuple)):
                cleaned: list[str] = []
                for item in validated[list_key]:
                    s = str(item).strip()
                    if s and s not in cleaned:
                        cleaned.append(s)
                rules[list_key] = cleaned
        if "ignore_libraries" in validated and isinstance(validated["ignore_libraries"], (list, tuple)):
            clean_libs = []
            for lib in validated["ignore_libraries"]:
                s = str(lib).strip()
                if s and s not in clean_libs:
                    clean_libs.append(s)
            rules["ignore_libraries"] = clean_libs
        if "ignore_path_patterns" in validated and isinstance(validated["ignore_path_patterns"], (list, tuple)):
            clean_patterns = []
            for pat in validated["ignore_path_patterns"]:
                s = str(pat).strip()
                if s:
                    try:
                        re.compile(s)
                        if s not in clean_patterns:
                            clean_patterns.append(s)
                    except re.error:
                        logger.warning(f"Ignoring invalid regex pattern in rules: {s}")
            rules["ignore_path_patterns"] = clean_patterns

        self._save_settings()
        logger.info("Rules and filters configuration updated and saved to disk.")
        return self.get_rules_settings()

    def get_effective_threshold(self, media_type: str) -> float:
        """Return the effective scrobble threshold percentage for the media type."""
        rules = self.get_rules_settings()
        m_type = (media_type or "").lower().strip()
        if m_type == "movie":
            if "movie_scrobble_threshold" in rules and rules["movie_scrobble_threshold"] is not None:
                return float(rules["movie_scrobble_threshold"])
            return float(getattr(self.config, "MOVIE_SCROBBLE_THRESHOLD", 90.0))
        if "scrobble_threshold" in rules and rules["scrobble_threshold"] is not None:
            return float(rules["scrobble_threshold"])
        return float(self.config.get_threshold(m_type))

    def is_media_allowed(self, media: Any) -> tuple[bool, str]:
        """Evaluates whether the given media item is allowed to be scrobbled or processed.

        Returns (True, "Allowed") or (False, "reason for bypass").
        """
        rules = self.get_rules_settings()
        min_dur = rules.get("min_duration_seconds", 300)
        apply_to_eps = rules.get("apply_min_duration_to_episodes", False)
        ignore_libs = [str(x).strip().lower() for x in rules.get("ignore_libraries", []) if str(x).strip()]
        ignore_patterns = rules.get("ignore_path_patterns", [])
        requires_evidence = getattr(media, "_requires_filter_evidence", False) is True
        allowed_libs = []
        if requires_evidence:
            ignore_libs.extend(name.strip().lower() for name in self.config.EXCLUDED_LIBRARIES if name.strip())
            allowed_libs = [name.strip().lower() for name in self.get_allowed_libraries() if name.strip()]

        # 1. Check Library Name Exclusion
        lib_title = str(getattr(media, "library_section_title", "") or "").strip().lower()
        if lib_title and any(lib_title == ex for ex in ignore_libs):
            return False, f"Library section '{getattr(media, 'library_section_title', '')}' is ignored in rules"
        if lib_title and allowed_libs and lib_title not in allowed_libs:
            return False, "Library section is outside the allowed list."

        # 2. Check Minimum Duration
        media_type = str(getattr(media, "media_type", "") or "").lower().strip()
        duration_ms = getattr(media, "duration_ms", None)
        has_duration = isinstance(duration_ms, (int, float)) and not isinstance(duration_ms, bool) and duration_ms > 0
        should_check_duration = media_type == "movie" or (apply_to_eps and media_type in ("episode", "show"))
        if (
            isinstance(duration_ms, (int, float))
            and not isinstance(duration_ms, bool)
            and duration_ms > 0
            and should_check_duration
        ):
            duration_s = duration_ms / 1000.0
            if duration_s < min_dur:
                return False, f"Duration below minimum threshold ({int(duration_s)}s < {min_dur}s)"

        # 3. Check File Path Regex Exclusion
        file_path = media_file_path(media)

        if file_path and ignore_patterns:
            for pat in ignore_patterns:
                try:
                    if re.search(pat, file_path, re.IGNORECASE):
                        return False, f"File path matched ignore pattern '{pat}'"
                except re.error:
                    continue

        if requires_evidence and (
            ((ignore_libs or allowed_libs) and not lib_title)
            or (ignore_patterns and not file_path)
            or (should_check_duration and min_dur > 0 and not has_duration)
        ):
            return False, "The saved event lacks evidence required by current media rules."

        return True, "Allowed"

    def get_all_settings(self, mask_token: bool = True) -> dict[str, Any]:
        """Returns the full runtime settings dictionary."""
        return {
            "servers": dict(self._settings["servers"]),
            "trackers": dict(self._settings["trackers"]),
            "letterboxd_local_diary": self.is_letterboxd_local_diary_enabled(),
            "credentials": {
                t: self.get_tracker_credentials(t, mask=mask_token)
                for t in ("trakt", "simkl", "tmdb", "anilist", "mal", "letterboxd")
            },
            "reconciliation": self.get_reconciliation_settings(mask_token=mask_token),
            "arr": self.get_arr_settings(mask=mask_token),
            "rules": self.get_rules_settings(),
            "notifications": self.get_notifications(mask=mask_token),
            "backup_schedule": self.get_backup_schedule_settings(),
            "keep_safe": self.get_keep_safe_settings(),
            "primary_tracker": self.get_primary_tracker(),
            "post_watch_hygiene": self.get_post_watch_hygiene_settings(),
            "session_polling": self.get_session_polling_settings(),
            "logs": self.get_log_archive_settings(),
            "multi_server_mirroring": self.is_multi_server_mirroring_enabled(),
            "external_url": self.get_external_url_override(),
            "external_url_info": {
                "override": self.get_external_url_override(),
                "environment": str(getattr(self.config, "EXTERNAL_URL", "") or ""),
                "effective": self.get_external_url_override() or str(getattr(self.config, "EXTERNAL_URL", "") or ""),
                "source": "dashboard"
                if self.get_external_url_override()
                else "environment"
                if str(getattr(self.config, "EXTERNAL_URL", "") or "").strip()
                else "unset",
            },
            "sync_collection": self.is_sync_collection_enabled(),
            "sync_collection_info": self.get_sync_collection_info(),
            "backup_retention_count": self.get_backup_retention_count(),
            "anime_auto_detect": self.get_anime_auto_detect(),
            "background_cloud_sync_interval_hours": self.get_background_cloud_sync_interval_hours(),
            "max_event_history": self.get_max_event_history(),
        }

    def get_keep_safe_settings(self) -> dict[str, Any]:
        """Return Keep-Safe Plex label sync settings with .env fallback."""
        with self._lock:
            defaults = default_keep_safe(self.config)
            stored = self._settings.get("keep_safe")
            res: dict[str, Any] = dict(defaults)
            if isinstance(stored, dict):
                for key, val in stored.items():
                    if key in res and val is not None:
                        res[key] = val
            return res

    @persisted_mutation("_settings", RuntimeError)
    def update_keep_safe_settings(self, updates: dict[str, Any]) -> dict[str, Any]:
        """Validate, update, and persist Keep-Safe Plex label sync settings."""
        from app.services.settings_domains import keep_safe_fields

        validated = keep_safe_fields(updates)
        current = self.get_keep_safe_settings()
        if "enabled" in validated:
            current["enabled"] = bool(validated["enabled"])
        if "label" in validated:
            current["label"] = str(validated["label"]).strip() or "keep"
        if "source_type" in validated:
            src = str(validated["source_type"]).strip().lower()
            if src and src not in ALLOWED_SOURCE_TYPES:
                raise ValueError(f"keep_safe.source_type must be one of: {', '.join(ALLOWED_SOURCE_TYPES)}.")
            current["source_type"] = src
        if "list_slug" in validated:
            current["list_slug"] = str(validated["list_slug"]).strip()
        if "list_username" in validated:
            current["list_username"] = str(validated["list_username"]).strip()
        if "mdblist_url" in validated:
            raw_url = str(validated["mdblist_url"]).strip()
            if raw_url:
                try:
                    current["mdblist_url"] = validate_mdblist_url(raw_url, resolve_dns=False)
                except ListSourceError as exc:
                    raise ValueError(str(exc)) from exc
            else:
                current["mdblist_url"] = ""
        if "sync_time" in validated:
            raw_time = str(validated["sync_time"]).strip()
            parsed = parse_daily_time(raw_time)
            if parsed is None:
                raise ValueError("keep_safe.sync_time must be in HH:MM 24-hour format.")
            current["sync_time"] = f"{parsed[0]:02d}:{parsed[1]:02d}"
        if "sync_timezone" in validated:
            cleaned_tz = str(validated["sync_timezone"] or "").strip()
            if not cleaned_tz:
                current["sync_timezone"] = "UTC"
            else:
                try:
                    ZoneInfo(cleaned_tz)
                except (ZoneInfoNotFoundError, ValueError) as exc:
                    raise ValueError(f"Invalid IANA timezone: '{cleaned_tz}'.") from exc
                current["sync_timezone"] = cleaned_tz
        self._settings["keep_safe"] = current
        self._save_settings()
        logger.info(
            "Keep-safe sync settings updated: enabled=%s, source=%s", current["enabled"], current["source_type"]
        )
        return self.get_keep_safe_settings()

    def get_backup_schedule_settings(self) -> dict[str, Any]:
        """Return automated local backup schedule settings."""
        with self._lock:
            defaults = default_backup_schedule(self.config)
            stored = self._settings.get("backup_schedule")
            res: dict[str, Any] = dict(defaults)
            if isinstance(stored, dict):
                if "enabled" in stored and type(stored["enabled"]) is bool:
                    res["enabled"] = stored["enabled"]
                if (
                    "interval_hours" in stored
                    and isinstance(stored["interval_hours"], int)
                    and not isinstance(stored["interval_hours"], bool)
                ):
                    res["interval_hours"] = max(
                        BACKUP_SCHEDULE_INTERVAL_MIN_HOURS,
                        min(BACKUP_SCHEDULE_INTERVAL_MAX_HOURS, stored["interval_hours"]),
                    )
            return res

    @persisted_mutation("_settings", RuntimeError)
    def update_backup_schedule_settings(self, updates: dict[str, Any]) -> dict[str, Any]:
        """Update automated local backup schedule settings and persist to disk."""
        current = self.get_backup_schedule_settings()
        if "enabled" in updates and updates["enabled"] is not None:
            if type(updates["enabled"]) is not bool:
                raise ValueError("backup_schedule.enabled must be a boolean.")
            current["enabled"] = updates["enabled"]
        if "interval_hours" in updates and updates["interval_hours"] is not None:
            raw_interval = updates["interval_hours"]
            if isinstance(raw_interval, (bool, float)):
                raise ValueError("backup_schedule.interval_hours must be an integer.")
            try:
                interval = int(raw_interval)
            except (TypeError, ValueError) as exc:
                raise ValueError("backup_schedule.interval_hours must be an integer.") from exc
            current["interval_hours"] = max(
                BACKUP_SCHEDULE_INTERVAL_MIN_HOURS,
                min(BACKUP_SCHEDULE_INTERVAL_MAX_HOURS, interval),
            )
        self._settings["backup_schedule"] = current
        self._save_settings()
        logger.info(
            "Automated backup schedule updated: enabled=%s, interval_hours=%s",
            current["enabled"],
            current["interval_hours"],
        )
        return self.get_backup_schedule_settings()

    def get_session_polling_settings(self) -> dict[str, Any]:
        """Return opt-in media server session polling fallback settings."""
        with self._lock:
            defaults = default_session_polling(self.config)
            stored = self._settings.get("session_polling")
            res: dict[str, Any] = {
                "enabled": bool(defaults.get("enabled", False)),
                "interval_seconds": int(defaults.get("interval_seconds", 20)),
                "servers": dict(defaults.get("servers") or {"plex": True, "jellyfin": True, "emby": True}),
            }
            if isinstance(stored, dict):
                if "enabled" in stored and type(stored["enabled"]) is bool:
                    res["enabled"] = stored["enabled"]
                if (
                    "interval_seconds" in stored
                    and isinstance(stored["interval_seconds"], int)
                    and not isinstance(stored["interval_seconds"], bool)
                ):
                    res["interval_seconds"] = max(
                        SESSION_POLLING_INTERVAL_MIN_SECONDS,
                        min(SESSION_POLLING_INTERVAL_MAX_SECONDS, stored["interval_seconds"]),
                    )
                if isinstance(stored.get("servers"), dict):
                    for server_name in ("plex", "jellyfin", "emby"):
                        if server_name in stored["servers"] and type(stored["servers"][server_name]) is bool:
                            res["servers"][server_name] = stored["servers"][server_name]
            return res

    @persisted_mutation("_settings", RuntimeError)
    def update_session_polling_settings(self, updates: dict[str, Any]) -> dict[str, Any]:
        """Update opt-in media server session polling fallback settings and persist."""
        current = self.get_session_polling_settings()
        if "enabled" in updates and updates["enabled"] is not None:
            if type(updates["enabled"]) is not bool:
                raise ValueError("session_polling.enabled must be a boolean.")
            current["enabled"] = updates["enabled"]
        if "interval_seconds" in updates and updates["interval_seconds"] is not None:
            raw_interval = updates["interval_seconds"]
            if isinstance(raw_interval, (bool, float)):
                raise ValueError("session_polling.interval_seconds must be an integer.")
            try:
                interval = int(raw_interval)
            except (TypeError, ValueError) as exc:
                raise ValueError("session_polling.interval_seconds must be an integer.") from exc
            current["interval_seconds"] = max(
                SESSION_POLLING_INTERVAL_MIN_SECONDS,
                min(SESSION_POLLING_INTERVAL_MAX_SECONDS, interval),
            )
        if "servers" in updates and updates["servers"] is not None:
            raw_servers = updates["servers"]
            if not isinstance(raw_servers, dict):
                raise ValueError("session_polling.servers must be an object.")
            updated_servers = dict(current["servers"])
            for raw_key, raw_val in raw_servers.items():
                key = str(raw_key).lower().strip()
                if key not in updated_servers:
                    continue
                if type(raw_val) is not bool:
                    raise ValueError(f"session_polling.servers.{key} must be a boolean.")
                updated_servers[key] = raw_val
            current["servers"] = updated_servers
        self._settings["session_polling"] = current
        self._save_settings()
        logger.info(
            "Session polling settings updated: enabled=%s, interval_seconds=%s, servers=%s",
            current["enabled"],
            current["interval_seconds"],
            current["servers"],
        )
        return self.get_session_polling_settings()

    def get_log_archive_settings(self) -> dict[str, int]:
        """Return the active bounded log archive policy."""
        with self._lock:
            defaults = self.config.normalize_log_archive_settings(
                getattr(self.config, "LOG_ARCHIVE_MAX_BYTES", 10_485_760),
                getattr(self.config, "LOG_ARCHIVE_BACKUP_COUNT", 5),
            )
            self._settings.setdefault("logs", defaults)
            return dict(self._settings["logs"])

    @persisted_mutation("_settings", RuntimeError)
    def update_all_settings(self, data: dict[str, Any]) -> dict[str, Any]:
        """Update any subset of settings and persist to disk."""
        self._settings["servers"].update(toggle_settings(data.get("servers")))
        self._settings["trackers"].update(toggle_settings(data.get("trackers"), trackers=True))
        if (local_diary := validate_toggle(data.get("letterboxd_local_diary"))) is not None:
            self._settings["letterboxd_local_diary"] = local_diary

        if "credentials" in data and isinstance(data["credentials"], dict):
            for trk, creds in data["credentials"].items():
                if isinstance(creds, dict):
                    self.update_tracker_credentials(trk, creds)

        if "reconciliation" in data and isinstance(data["reconciliation"], dict):
            self.update_reconciliation_settings(data["reconciliation"])

        if "arr" in data and isinstance(data["arr"], dict):
            self.update_arr_settings(data["arr"])

        if "rules" in data and isinstance(data["rules"], dict):
            self.update_rules_settings(data["rules"])

        if "notifications" in data and isinstance(data["notifications"], dict):
            self.update_notifications(data["notifications"])

        if "backup_schedule" in data and isinstance(data["backup_schedule"], dict):
            self.update_backup_schedule_settings(data["backup_schedule"])

        if "keep_safe" in data and isinstance(data["keep_safe"], dict):
            self.update_keep_safe_settings(data["keep_safe"])

        if "primary_tracker" in data and isinstance(data["primary_tracker"], str):
            self.set_primary_tracker(data["primary_tracker"])

        if "post_watch_hygiene" in data and isinstance(data["post_watch_hygiene"], dict):
            self.update_post_watch_hygiene_settings(data["post_watch_hygiene"])

        if "session_polling" in data and isinstance(data["session_polling"], dict):
            self.update_session_polling_settings(data["session_polling"])

        logs = data.get("logs")
        if isinstance(logs, dict):
            log_settings = self._settings.setdefault("logs", self.get_log_archive_settings())
            if "max_bytes" in logs:
                try:
                    log_settings["max_bytes"] = max(1_048_576, min(67_108_864, int(logs["max_bytes"])))
                except (ValueError, TypeError):
                    raise ValueError("Log archive size must be an integer number of bytes.")
            if "backup_count" in logs:
                try:
                    log_settings["backup_count"] = max(1, min(50, int(logs["backup_count"])))
                except (ValueError, TypeError):
                    raise ValueError("Log archive count must be an integer.")
            self._settings["logs"] = self.config.normalize_log_archive_settings(
                log_settings["max_bytes"], log_settings["backup_count"]
            )

        mirroring = validate_toggle(data.get("multi_server_mirroring"))
        if mirroring is not None:
            self._settings["multi_server_mirroring"] = mirroring

        if "external_url" in data:
            self._settings["external_url"] = normalize_external_url(data.get("external_url"))

        sync_collection_updated = False
        if "sync_collection" in data:
            raw_sync_collection = data["sync_collection"]
            if raw_sync_collection is None or type(raw_sync_collection) is bool:
                self._settings["sync_collection"] = raw_sync_collection
                sync_collection_updated = True
            else:
                raise ValueError("sync_collection must be a boolean or null.")

        if "backup_retention_count" in data:
            raw_ret = data["backup_retention_count"]
            if raw_ret is None:
                self._settings["backup_retention_count"] = None
            elif isinstance(raw_ret, (bool, float)):
                raise ValueError("backup_retention_count must be an integer or null.")
            else:
                try:
                    self._settings["backup_retention_count"] = max(
                        BACKUP_RETENTION_MIN, min(BACKUP_RETENTION_MAX, int(raw_ret))
                    )
                except (TypeError, ValueError) as exc:
                    raise ValueError("backup_retention_count must be an integer or null.") from exc

        if "anime_auto_detect" in data:
            raw_anime = data["anime_auto_detect"]
            if raw_anime is None or type(raw_anime) is bool:
                self._settings["anime_auto_detect"] = raw_anime
            else:
                raise ValueError("anime_auto_detect must be a boolean or null.")

        if "background_cloud_sync_interval_hours" in data:
            raw_bg = data["background_cloud_sync_interval_hours"]
            if raw_bg is None:
                self._settings["background_cloud_sync_interval_hours"] = None
            elif isinstance(raw_bg, (bool, float)):
                raise ValueError("background_cloud_sync_interval_hours must be an integer or null.")
            else:
                try:
                    self._settings["background_cloud_sync_interval_hours"] = max(
                        0, min(CLOUD_SYNC_INTERVAL_MAX_HOURS, int(raw_bg))
                    )
                except (TypeError, ValueError) as exc:
                    raise ValueError("background_cloud_sync_interval_hours must be an integer or null.") from exc

        if "max_event_history" in data:
            raw_max = data["max_event_history"]
            if raw_max is None:
                self._settings["max_event_history"] = None
            elif isinstance(raw_max, (bool, float)):
                raise ValueError("max_event_history must be an integer or null.")
            else:
                try:
                    self._settings["max_event_history"] = max(
                        MAX_EVENT_HISTORY_MIN, min(MAX_EVENT_HISTORY_MAX, int(raw_max))
                    )
                except (TypeError, ValueError) as exc:
                    raise ValueError("max_event_history must be an integer or null.") from exc

        self._save_settings()
        if sync_collection_updated:
            info = self.get_sync_collection_info()
            logger.info(
                "Collection sync setting updated: effective=%s (source=%s)",
                info["effective"],
                info["source"],
            )
        return self.get_all_settings(mask_token=True)


@lru_cache(maxsize=1)
def _legacy_default() -> SettingsManager:
    """Construct the compatibility default only when explicitly requested."""
    Config.ensure_environment()
    return SettingsManager()


def __getattr__(name: str) -> Any:
    if name == "settings_mgr":
        return _legacy_default()
    raise AttributeError(name)
