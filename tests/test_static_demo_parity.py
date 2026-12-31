"""Contract tests that keep scripts/generate_static_demo.py in sync with the live app."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

from app.config import Config
from app.services.settings_manager import SettingsManager

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEMO_SCRIPT = PROJECT_ROOT / "scripts" / "generate_static_demo.py"
MODULES_DIR = PROJECT_ROOT / "app" / "static" / "dashboard_modules"

# Settings intentionally omitted from clientState.settings in the static demo.
# Adding a new setting to SettingsManager requires either adding it to
# scripts/generate_static_demo.py or explicitly documenting it here.
ALLOWED_OMITTED_TOP_LEVEL_SETTINGS = {
    "anime_auto_detect",
    "backup_retention_count",
    "external_url",
    "external_url_info",
    "sync_collection",
    "sync_collection_info",
}

ALLOWED_OMITTED_SECTION_KEYS: dict[str, set[str]] = {
    "credentials": {"letterboxd", "tmdb"},
    "reconciliation": {"enabled", "has_token", "is_token_set", "masked_token"},
    "arr": {
        "auto_add_from_watchlist",  # Demo uses legacy alias auto_add_watchlist
        "radarr_quality_profile_id",
        "radarr_root_folder",
        "sonarr_quality_profile_id",
        "sonarr_root_folder",
    },
    "rules": {"allowed_libraries", "allowed_users", "scrobble_mode"},
    "notifications": {
        "failure_alerts",
        "gotify_priority",
        "gotify_token",
        "gotify_url",
        "matrix_access_token",
        "matrix_homeserver_url",
        "matrix_room_id",
        "notification_routes",
        "token_expiry_warning_hours",
        "weekly_digest_day",
        "weekly_digest_enabled",
        "weekly_digest_hour",
    },
}

# Frontend /api/... prefixes intentionally not intercepted in generate_static_demo.py
# (e.g. handled natively inside isDemo JS branches, SSE/auth/admin-only, or destructive actions).
DEMO_EXEMPT_API_PREFIXES = (
    "/api/account",
    "/api/admin",
    "/api/analytics/export",
    "/api/arr/add",
    "/api/arr/config",
    "/api/automation",
    "/api/backup",
    "/api/debug/listen-status",
    "/api/health/recovery",
    "/api/incognito",
    "/api/notifications/digest",
    "/api/notifications/incidents",
    "/api/notifications/preview-route",
    "/api/queue/items",
    "/api/restore",
    "/api/stream",
    "/api/sync/register-webhook",
    "/api/trackers/status",
    "/api/trakt/disconnect",
)


def _extract_demo_settings() -> dict[str, object]:
    demo_src = DEMO_SCRIPT.read_text(encoding="utf-8")
    match = re.search(r"\n            settings:\s*(\{\{.*?\n            \}\})\n        \}\};", demo_src, re.S)
    assert match is not None, "Could not locate clientState.settings in scripts/generate_static_demo.py"
    js_obj = match.group(1).replace("{{", "{").replace("}}", "}")
    output = subprocess.check_output(["node", "-e", f"console.log(JSON.stringify(({js_obj})))"], text=True)
    parsed = json.loads(output)
    assert isinstance(parsed, dict)
    return parsed


def test_static_demo_settings_hub_parity(tmp_path: Path) -> None:
    """Every SettingsManager section/key must exist in demo clientState.settings or be allowlisted."""
    defaults = SettingsManager(config=Config, settings_file=tmp_path / "settings.json").get_all_settings()
    demo_settings = _extract_demo_settings()

    missing_top = sorted(set(defaults) - set(demo_settings) - ALLOWED_OMITTED_TOP_LEVEL_SETTINGS)
    assert not missing_top, (
        f"New top-level settings missing from scripts/generate_static_demo.py clientState.settings: {missing_top}"
    )

    missing_nested: dict[str, list[str]] = {}
    for section, value in defaults.items():
        if isinstance(value, dict) and isinstance(demo_settings.get(section), dict):
            demo_section = demo_settings[section]
            assert isinstance(demo_section, dict)
            allowed = ALLOWED_OMITTED_SECTION_KEYS.get(section, set())
            missing = sorted(set(value) - set(demo_section) - allowed)
            if missing:
                missing_nested[section] = missing
    assert not missing_nested, (
        f"New Settings Hub keys missing from scripts/generate_static_demo.py clientState.settings: {missing_nested}"
    )


def test_static_demo_api_mock_coverage() -> None:
    """Every /api/... path referenced by dashboard JS modules must be mocked or exempted."""
    demo_src = DEMO_SCRIPT.read_text(encoding="utf-8")
    mock_matches = re.findall(
        r"path\.(?:endsWith|startsWith|includes)\(['\"](/api/[a-zA-Z0-9/_-]+)['\"]\)"
        r"|path === ['\"](/api/[a-zA-Z0-9/_-]+)['\"]",
        demo_src,
    )
    mock_paths = {a or b for a, b in mock_matches}

    js_paths: set[str] = set()
    for module in sorted(MODULES_DIR.glob("*.js")):
        for match in re.findall(r"['\"`](/api/[a-zA-Z0-9/_-]+)", module.read_text(encoding="utf-8")):
            js_paths.add(match.rstrip("/"))

    unmatched = []
    for path in sorted(js_paths):
        if any(path == m or path.startswith(m + "/") or path.endswith(m) for m in mock_paths):
            continue
        if any(path == prefix or path.startswith(prefix + "/") for prefix in DEMO_EXEMPT_API_PREFIXES):
            continue
        unmatched.append(path)

    assert not unmatched, (
        "Frontend /api/... endpoints missing from scripts/generate_static_demo.py mock fetch "
        f"(add a mock handler or document in DEMO_EXEMPT_API_PREFIXES): {unmatched}"
    )
