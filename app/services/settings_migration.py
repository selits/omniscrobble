"""Overlay supported fields from a settings document onto application defaults."""

from collections.abc import Callable
from copy import deepcopy
from typing import Any

from app.services.settings_domains import (
    AcquisitionSettings,
    LogArchiveSettings,
    MediaRules,
    NotificationSettings,
    ReconciliationSettings,
    notification_fields,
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
    for key, domain in (
        ("reconciliation", ReconciliationSettings),
        ("arr", AcquisitionSettings),
        ("rules", MediaRules),
    ):
        state[key].update(validate_fields(domain, document.get(key)))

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
    version = document.get("schema_version", 0)
    return state, version if type(version) is int else None
