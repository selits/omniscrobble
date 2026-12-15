"""Production graph ownership with real stores and injected integration boundaries."""

import asyncio
import json
import logging
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest

from app.composition import build_services
from app.config import Config
from app.plex_parser import ParsedMedia


def owned_config(directory):
    class RuntimeConfig(Config):
        pass

    for name, value in vars(Config).items():
        if isinstance(value, Path) and value.is_relative_to(Config.BASE_DIR):
            setattr(RuntimeConfig, name, directory / value.relative_to(Config.BASE_DIR))
    RuntimeConfig.SETTINGS_FILE = directory / "data" / "settings.json"
    return RuntimeConfig


@pytest.mark.asyncio
async def test_user_manager_reuses_primary_tracker_clients_after_restore(tmp_path):
    services = build_services(owned_config(tmp_path))
    try:
        primary = (services.trackers.trakt, services.trackers.simkl, services.trackers.anilist, services.trackers.mal)
        trackers = ("trakt", "simkl", "anilist", "mal")
        assert tuple(services.users.get_tracker_client(None, tracker) for tracker in trackers) == primary
        partner = services.users.get_tracker_client("partner", "simkl")
        assert partner is not services.trackers.simkl
        assert services.multi_tracker.simkl_client is services.trackers.simkl
        services.users.update_credentials(client_id="fixture-trakt-client")
        assert services.trackers.simkl.client_id != "fixture-trakt-client"
        assert partner.client_id != "fixture-trakt-client"

        await services.users.close_all(exclude=primary, invalidate=True)

        assert tuple(services.users.get_tracker_client(None, tracker) for tracker in trackers) == primary
        assert services.users.get_tracker_client("partner", "simkl") is not partner
    finally:
        await services.aclose()


@pytest.mark.asyncio
async def test_production_graphs_keep_settings_accounts_tokens_queues_and_households_separate(tmp_path, runtime):

    original_users = runtime.user_mgr
    first_config = owned_config(tmp_path / "first")
    second_config = owned_config(tmp_path / "second")
    first_config.CONFIG_ENCRYPTION_KEY = "first local test passphrase"
    second_config.CONFIG_ENCRYPTION_KEY = "second local test passphrase"
    first_config.SIMKL_ENABLED = second_config.SIMKL_ENABLED = True
    first_config.SIMKL_CLIENT_ID = "first-test-client"
    second_config.SIMKL_CLIENT_ID = "second-test-client"
    root_handlers = list(logging.getLogger().handlers)
    access_filters = list(logging.getLogger("uvicorn.access").filters)
    first = build_services(first_config)
    second = build_services(second_config)
    first_client = first.trackers.simkl.get_client()
    second_client = second.trackers.simkl.get_client()
    try:
        assert logging.getLogger().handlers == root_handlers
        assert logging.getLogger("uvicorn.access").filters == access_filters
        assert first.settings is not second.settings
        first.settings.set_tracker_enabled("simkl", False)
        assert not first.trackers.simkl.is_enabled()
        assert second.trackers.simkl.is_enabled()
        first.settings.update_notifications({"ntfy_url": "https://first.invalid/topic"})
        assert first.notifications._get_ntfy_url() == "https://first.invalid/topic"
        assert second.notifications._get_ntfy_url() == ""
        assert (
            first.acquisition.settings is first.reconciliation.settings is first.cloud_sync.settings is first.settings
        )
        assert first.multi_tracker.settings is first.settings
        assert first.multi_tracker.notifier is first.digest.notifier is first.notifications
        first.queue.enqueue("sync_history", {"movies": []})
        assert first.queue.get_pending_count() == 1
        assert second.queue.get_pending_count() == 0
        first.household.add_show("First show")
        assert first.household.get_shows() == ["First show"]
        assert second.household.get_shows() == []
        first.auth.create_account("casey", "first password")
        assert first.auth.authenticate("casey", "first password") is not None
        assert second.auth.authenticate("casey", "first password") is None
        first.trackers.trakt.save_tokens({"access_token": "first-test-token"})
        partner = first.users.get_client("partner")
        partner.save_tokens({"access_token": "partner-test-token"})
        assert not second.users.get_client("partner").is_authenticated()
        assert not second.trackers.trakt.is_authenticated()
        assert first.trackers.trakt.crypto.read_secure_json(first_config.TRAKT_TOKENS_FILE)["access_token"] == (
            "first-test-token"
        )
        assert json.loads(first_config.TRAKT_TOKENS_FILE.read_text())["encrypted"] is True
        assert not second_config.TRAKT_TOKENS_FILE.exists()
        assert first.users.get_tokens_file("partner").is_relative_to(first_config.BASE_DIR)
        # Building another graph leaves this app's dependencies unchanged.

        assert runtime.application_services is not first
        assert runtime.user_mgr is original_users
        first_worker = asyncio.create_task(asyncio.Event().wait())
        second_worker = asyncio.create_task(asyncio.Event().wait())
        first.worker_tasks["owned"] = first_worker
        second.worker_tasks["owned"] = second_worker
        await first.aclose()
        assert first_worker.cancelled()
        assert not second_worker.done()
        assert first_client.is_closed
        assert not second_client.is_closed
    finally:
        await first.aclose()
        await second.aclose()


@pytest.mark.asyncio
async def test_explicit_blank_credentials_and_crypto_never_inherit_process_defaults(tmp_path, monkeypatch):
    config = owned_config(tmp_path / "isolated")
    for name in (
        "PLEX_URL",
        "PLEX_TOKEN",
        "SONARR_URL",
        "SONARR_API_KEY",
        "RADARR_URL",
        "RADARR_API_KEY",
        "OVERSEERR_URL",
        "OVERSEERR_API_KEY",
        "TRAKT_CLIENT_ID",
        "TRAKT_CLIENT_SECRET",
        "SIMKL_CLIENT_ID",
        "SIMKL_CLIENT_SECRET",
        "MAL_CLIENT_ID",
        "MAL_CLIENT_SECRET",
        "CONFIG_ENCRYPTION_KEY",
    ):
        setattr(config, name, "")
        monkeypatch.setattr(Config, name, "foreign-process-value")
    services = build_services(config)
    try:
        assert services.reconciliation.plex.base_url == services.reconciliation.plex.token == ""
        assert services.sonarr.base_url == services.sonarr.api_key == ""
        assert services.radarr.base_url == services.radarr.api_key == ""
        assert services.acquisition.overseerr.base_url == services.acquisition.overseerr.api_key == ""
        for client in (services.trackers.trakt, services.trackers.simkl, services.trackers.mal):
            assert client.effective_client_id == ""
        services.trackers.trakt.save_tokens({"access_token": "isolated-test-token"})
        assert json.loads(config.TRAKT_TOKENS_FILE.read_text()) == {"access_token": "isolated-test-token"}
    finally:
        await services.aclose()


@pytest.mark.asyncio
async def test_owned_clock_controls_playback_echo_expiry_and_notification_cooldown(tmp_path):
    now = [100_000.0]
    config = owned_config(tmp_path)
    config.DISCORD_WEBHOOK_URL = "https://discord.example.invalid/webhook"
    services = build_services(config, clock=lambda: now[0])
    try:
        media = ParsedMedia(event="media.play", media_type="movie", title="Clock test", username="casey")
        session = services.playback.update_playback(media)
        assert session["updated_at"] == now[0]
        services.loop_prevention.ignore("item", ttl=10)
        now[0] += 11
        assert not services.loop_prevention.is_ignored("item")
        calls = []

        def respond(request):
            calls.append(request.url.path)
            return httpx.Response(204)

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            assert await services.notifications.send_token_expiry_alert(
                "Trakt", "test", "https://unused.invalid", client=client
            )
            now[0] += 86_399
            assert not await services.notifications.send_token_expiry_alert(
                "Trakt", "test", "https://unused.invalid", client=client
            )
            now[0] += 1
            assert await services.notifications.send_token_expiry_alert(
                "Trakt", "test", "https://unused.invalid", client=client
            )
        assert calls == ["/webhook", "/webhook"]
    finally:
        await services.aclose()


@pytest.mark.asyncio
async def test_graph_cleanup_closes_remaining_resources_after_a_close_failure(tmp_path, monkeypatch):
    services = build_services(owned_config(tmp_path))
    simkl_client = services.trackers.simkl.get_client()
    anilist_client = services.trackers.anilist.get_client()
    original_close = services.trackers.simkl.close
    failed_close = AsyncMock(side_effect=RuntimeError("close failed"))
    monkeypatch.setattr(services.trackers.trakt, "close", failed_close)
    with pytest.raises(RuntimeError, match="close failed"):
        await services.aclose()
    assert simkl_client.is_closed
    assert anilist_client.is_closed
    await original_close()
