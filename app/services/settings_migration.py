"""Overlay supported fields from a settings document onto application defaults."""

from collections.abc import Callable
from copy import deepcopy
from typing import Any

from app.services.settings_domains import (
    ALLOWED_PRIMARY_TRACKERS,
    BACKUP_SCHEDULE_INTERVAL_MAX_HOURS,
    BACKUP_SCHEDULE_INTERVAL_MIN_HOURS,
    SESSION_POLLING_INTERVAL_MAX_SECONDS,
    SESSION_POLLING_INTERVAL_MIN_SECONDS,
    AcquisitionSettings,
    BackupScheduleSettings,
    KeepSafeSettings,
    LogArchiveSettings,
    MediaRules,
    NotificationSettings,
    ReconciliationSettings,
    SessionPollingSettings,
    notification_fields,
    post_watch_hygiene_fields,
    toggle_settings,
    validate_credential,
    validate_fields,
    validate_toggle,
)
from app.services.url_resolver import normalize_external_url


def migrate_settings(
    document: dict[str, Any],
    defaults: dict[str, Any],
    notification_defaults: NotificationSettings,
    normalize_archive: Callable[[int, int], dict[str, int]],
) -> tuple[dict[str, Any], int | None]:
    """Read the unversioned and current shapes without rewriting the source file."""
    state = deepcopy(defaults)
    state["servers"].update(toggle_settings(document.get("servers")))
    for tracker_name, enabled in toggle_settings(document.get("trackers"), trackers=True).items():
        if tracker_name in state["trackers"]:
            state["trackers"][tracker_name] = enabled
    if (local_diary := validate_toggle(document.get("letterboxd_local_diary"))) is not None:
        state["letterboxd_local_diary"] = local_diary
    for key, domain in (
        ("reconciliation", ReconciliationSettings),
        ("arr", AcquisitionSettings),
        ("rules", MediaRules),
    ):
        state[key].update(validate_fields(domain, document.get(key)))

    if "backup_schedule" in state or isinstance(document.get("backup_schedule"), dict):
        backup_schedule = dict(state.get("backup_schedule") or {"enabled": False, "interval_hours": 24})
        raw_schedule = validate_fields(BackupScheduleSettings, document.get("backup_schedule"))
        if "enabled" in raw_schedule and type(raw_schedule["enabled"]) is bool:
            backup_schedule["enabled"] = raw_schedule["enabled"]
        raw_interval = (
            document.get("backup_schedule", {}).get("interval_hours")
            if isinstance(document.get("backup_schedule"), dict)
            else None
        )
        if isinstance(raw_interval, int) and not isinstance(raw_interval, bool):
            backup_schedule["interval_hours"] = max(
                BACKUP_SCHEDULE_INTERVAL_MIN_HOURS, min(BACKUP_SCHEDULE_INTERVAL_MAX_HOURS, raw_interval)
            )
        state["backup_schedule"] = backup_schedule

    if "keep_safe" in state or isinstance(document.get("keep_safe"), dict):
        keep_safe = dict(state.get("keep_safe") or {})
        raw_keep_safe = validate_fields(KeepSafeSettings, document.get("keep_safe"))
        keep_safe.update(raw_keep_safe)
        state["keep_safe"] = keep_safe

    if "session_polling" in state or isinstance(document.get("session_polling"), dict):
        default_sp = state.get("session_polling") or {
            "enabled": False,
            "interval_seconds": 20,
            "servers": {"plex": True, "jellyfin": True, "emby": True},
        }
        session_polling: dict[str, Any] = {
            "enabled": bool(default_sp.get("enabled", False)),
            "interval_seconds": int(default_sp.get("interval_seconds", 20)),
            "servers": dict(default_sp.get("servers") or {"plex": True, "jellyfin": True, "emby": True}),
        }
        raw_doc_sp = document.get("session_polling")
        raw_sp = validate_fields(SessionPollingSettings, raw_doc_sp)
        if "enabled" in raw_sp and type(raw_sp["enabled"]) is bool:
            session_polling["enabled"] = raw_sp["enabled"]
        raw_sp_interval = raw_doc_sp.get("interval_seconds") if isinstance(raw_doc_sp, dict) else None
        if isinstance(raw_sp_interval, int) and not isinstance(raw_sp_interval, bool):
            session_polling["interval_seconds"] = max(
                SESSION_POLLING_INTERVAL_MIN_SECONDS,
                min(SESSION_POLLING_INTERVAL_MAX_SECONDS, raw_sp_interval),
            )
        if isinstance(raw_doc_sp, dict) and isinstance(raw_doc_sp.get("servers"), dict):
            for srv, enabled in toggle_settings(raw_doc_sp.get("servers")).items():
                if srv in session_polling["servers"]:
                    session_polling["servers"][srv] = enabled
        state["session_polling"] = session_polling

    credentials = document.get("credentials")
    if isinstance(credentials, dict):
        for tracker, values in credentials.items():
            if isinstance(values, dict):
                key = tracker.lower().strip()
                normalized = "mal" if key == "myanimelist" else key
                if normalized not in state["credentials"]:
                    continue
                target = state["credentials"][normalized]
                for field, raw in values.items():
                    value = validate_credential(raw)
                    if value is not None:
                        target[field] = value

    notifications = document.get("notifications")
    overrides = notification_fields(notifications) if isinstance(notifications, dict) else {}
    if "notification_routes" in overrides:
        routes = deepcopy(notification_defaults.get("notification_routes", {}))
        for event, route in overrides["notification_routes"].items():
            routes[event].update(route)
        overrides["notification_routes"] = routes
    if "failure_alerts" in overrides:
        base_fa = deepcopy(notification_defaults.get("failure_alerts", {}))
        patch_fa = overrides["failure_alerts"]
        if isinstance(patch_fa, dict):
            if "categories" in patch_fa and isinstance(base_fa.get("categories"), dict):
                base_fa["categories"].update(patch_fa["categories"])
            if "tracker_overrides" in patch_fa and isinstance(base_fa.get("tracker_overrides"), dict):
                base_fa["tracker_overrides"].update(patch_fa["tracker_overrides"])
            for flag in ("transient_retry_alerts", "incident_reminder_24h", "incident_recovery_alerts"):
                if flag in patch_fa:
                    base_fa[flag] = patch_fa[flag]
        overrides["failure_alerts"] = base_fa
    state["notifications"] = overrides

    state["logs"].update(validate_fields(LogArchiveSettings, document.get("logs")))
    state["logs"] = normalize_archive(state["logs"]["max_bytes"], state["logs"]["backup_count"])
    mirroring = validate_toggle(document.get("multi_server_mirroring"))
    if mirroring is not None:
        state["multi_server_mirroring"] = mirroring
    if "external_url" in document:
        try:
            state["external_url"] = normalize_external_url(document.get("external_url"))
        except ValueError:
            # Keep startup resilient; the invalid saved value is surfaced as empty.
            state["external_url"] = ""
    if "sync_collection" in document:
        raw_sync_collection = document.get("sync_collection")
        if raw_sync_collection is None:
            state["sync_collection"] = None
        else:
            sync_col = validate_toggle(raw_sync_collection)
            if sync_col is not None:
                state["sync_collection"] = sync_col
    raw_hidden_shows = document.get("up_next_hidden_shows")
    if isinstance(raw_hidden_shows, list):
        seen_hidden: set[str] = set()
        sanitized_hidden: list[str] = []
        for item in raw_hidden_shows:
            cleaned = str(item or "").strip()
            key = cleaned.lower()
            if cleaned and key not in seen_hidden:
                seen_hidden.add(key)
                sanitized_hidden.append(cleaned)
                if len(sanitized_hidden) >= 200:
                    break
        state["up_next_hidden_shows"] = sanitized_hidden
    raw_notified_drops = document.get("up_next_notified_drops")
    if isinstance(raw_notified_drops, list):
        seen_drops: set[str] = set()
        sanitized_drops: list[str] = []
        for item in raw_notified_drops:
            cleaned = str(item or "").strip()
            if cleaned and cleaned not in seen_drops:
                seen_drops.add(cleaned)
                sanitized_drops.append(cleaned)
        state["up_next_notified_drops"] = sanitized_drops[-200:]
    raw_primary = document.get("primary_tracker")
    if isinstance(raw_primary, str):
        norm_primary = raw_primary.strip().lower()
        if norm_primary in ALLOWED_PRIMARY_TRACKERS:
            state["primary_tracker"] = norm_primary
    raw_hygiene = document.get("post_watch_hygiene")
    if isinstance(raw_hygiene, dict):
        hygiene = dict(state.get("post_watch_hygiene") or {})
        hygiene.update(post_watch_hygiene_fields(raw_hygiene))
        state["post_watch_hygiene"] = hygiene
    version = document.get("schema_version", 0)
    return state, version if type(version) is int else None
