"""Settings compatibility across legacy documents, runtime patches, and failed saves."""

import json
from pathlib import Path

import pytest

from app.config import Config
from app.services.crypto_manager import CryptoManager, is_encrypted_payload
from app.services.settings_manager import SettingsManager


@pytest.fixture
def config(tmp_path: Path) -> type[Config]:
    class LocalConfig(Config):
        BASE_DIR = tmp_path
        SETTINGS_FILE = tmp_path / "settings.json"
        TRAKT_TOKENS_FILE = tmp_path / "trakt_tokens.json"
        PLEX_ENABLED = False
        JELLYFIN_ENABLED = None
        EMBY_ENABLED = None
        SONARR_QUALITY_PROFILE_ID = 12
        TELEGRAM_CHAT_ID = "default-chat"

    return LocalConfig


def test_listener_upgrade_reads_owned_config_and_history(config, monkeypatch):
    # A different configuration in the process environment cannot enable Plex.
    monkeypatch.setenv("PLEX_URL", "https://example.invalid")
    monkeypatch.setattr(config, "PLEX_ENABLED", None)
    manager = SettingsManager(config, data_dir=config.BASE_DIR, crypto=CryptoManager(""))
    assert not manager.is_server_enabled("plex")

    monkeypatch.setattr(config, "PLEX_ENABLED", False)
    (config.BASE_DIR / "events.json").write_text(json.dumps([None, {"server": "jellyfin"}]))
    manager = SettingsManager(config, data_dir=config.BASE_DIR, crypto=CryptoManager(""))
    assert not manager.is_server_enabled("plex")
    assert manager.is_server_enabled("jellyfin")
    assert not manager.is_server_enabled("emby")


def test_legacy_restore_rebuilds_settings_over_defaults(config):
    manager = SettingsManager(config, data_dir=config.BASE_DIR, crypto=CryptoManager(""))
    manager.update_all_settings(
        {
            "servers": {"emby": True},
            "notifications": {"telegram_chat_id": "previous-chat"},
            "arr": {"sonarr_quality_profile_id": 34},
        }
    )
    legacy = {
        "servers": {"jellyfin": "true", "plex": ["invalid"]},
        "trackers": {"myanimelist": "off"},
        "arr": {"search_on_add": "false", "sonarr_quality_profile_id": "invalid"},
        "rules": {"scrobble_threshold": "83", "min_duration_seconds": {"invalid": 12}},
        "notifications": {"notification_routes": {"rate": {"severity": "high"}}},
    }
    original = json.dumps(legacy)
    config.SETTINGS_FILE.write_text(original)
    manager._load_settings()

    assert manager.is_server_enabled("jellyfin")
    assert not manager.is_server_enabled("plex")
    assert not manager.is_server_enabled("emby")
    assert not manager.is_tracker_enabled("mal")
    assert manager.get_arr_settings()["search_on_add"] is False
    assert manager.get_arr_settings()["sonarr_quality_profile_id"] == 12
    assert manager.get_rules_settings()["scrobble_threshold"] == 83
    assert manager.get_rules_settings()["min_duration_seconds"] == config.MIN_DURATION_SECONDS
    notifications = manager.get_notifications()
    assert notifications["telegram_chat_id"] == "default-chat"
    assert notifications["notification_routes"]["rate"]["severity"] == "high"
    assert "discord" in notifications["notification_routes"]["rate"]["destinations"]
    assert config.SETTINGS_FILE.read_text() == original


def test_bulk_settings_commit_once_and_roll_back_on_atomic_write_failure(config, monkeypatch):
    crypto = CryptoManager("test-only encryption key")
    manager = SettingsManager(config, data_dir=config.BASE_DIR, crypto=crypto)
    manager.update_arr_settings({"sonarr_api_key": "sample-key", "search_on_add": "false"})
    manager.set_overseerr_enabled(True)
    original = config.SETTINGS_FILE.read_bytes()
    assert is_encrypted_payload(json.loads(original))
    before = manager.get_all_settings(mask_token=False)

    calls = []

    def fail_replace(source, target):
        calls.append(target)
        raise OSError("test replacement failure")

    with monkeypatch.context() as patch:
        patch.setattr("app.services.atomic_writer.os.replace", fail_replace)
        with pytest.raises(OSError, match="test replacement failure"):
            manager.update_all_settings(
                {
                    "servers": {"plex": True},
                    "arr": {"clear_sonarr_api_key": True},
                    "notifications": {"weekly_digest_enabled": "yes"},
                }
            )
    assert calls == [config.SETTINGS_FILE]
    assert config.SETTINGS_FILE.read_bytes() == original
    assert manager.get_all_settings(mask_token=False) == before

    reloaded = SettingsManager(config, data_dir=config.BASE_DIR, crypto=crypto)
    assert reloaded.get_all_settings(mask_token=False) == before
    assert reloaded.get_arr_settings()["sonarr_api_key"] == "••••••••-key"
    assert reloaded.is_overseerr_enabled()
    assert reloaded.get_arr_settings()["search_on_add"] is False
