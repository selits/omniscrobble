"""Provider delivery keeps diagnostics and cooldowns scoped to the notifier."""

import asyncio
from types import SimpleNamespace

import httpx
import pytest

from app.config import Config
from app.plex_parser import ParsedMedia
from app.services.notifier import Notifier


class DeliveryConfig(Config):
    DISCORD_WEBHOOK_URL = "https://discord.example.invalid/hooks/sample"
    TELEGRAM_BOT_TOKEN = "sample-bot"
    TELEGRAM_CHAT_ID = "sample-chat"
    NTFY_URL = "https://ntfy.example.invalid/topic"
    NTFY_AUTH_TOKEN = "sample-ntfy-key"
    PUSHOVER_USER_KEY = "sample-recipient"
    PUSHOVER_API_TOKEN = "sample-pushover-key"
    GOTIFY_URL = "https://gotify.example.invalid"
    GOTIFY_TOKEN = "sample-gotify-key"
    MATRIX_HOMESERVER_URL = "https://matrix.example.invalid"
    MATRIX_ACCESS_TOKEN = "sample-matrix-key"
    MATRIX_ROOM_ID = "!sample:matrix.example.invalid"


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", ["discord", "telegram", "ntfy", "pushover", "gotify", "matrix"])
async def test_channel_test_reports_status_without_exposing_provider_errors(channel):
    notifier = Notifier(DeliveryConfig, settings=SimpleNamespace(get_custom_notifications=dict))
    private_detail = "private-infrastructure.example.invalid/private-token"

    async def respond(request):
        return httpx.Response(502, text=private_detail)

    async def fail(request):
        raise httpx.ConnectError(private_detail, request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        success, message = await notifier.send_test_notification(channel, client=client)
        assert not success
        assert "HTTP 502" in message
        assert private_detail not in message

    async with httpx.AsyncClient(transport=httpx.MockTransport(fail)) as client:
        success, message = await notifier.send_test_notification(channel, client=client)
        assert not success
        assert message.startswith("Failed to connect to ")
        assert private_detail not in message


@pytest.mark.asyncio
async def test_failure_cleanup_does_not_expire_token_cooldown_and_starts_at_epoch(caplog):
    now = [0.0]
    overrides = {
        "notification_routes": {
            "token_expiry": {"destinations": ["discord"]},
            "failure": {"destinations": ["discord"], "profiles": ["Casey"]},
        },
    }
    notifier = Notifier(
        DeliveryConfig, settings=SimpleNamespace(get_custom_notifications=lambda: overrides), clock=lambda: now[0]
    )
    requests = []

    async def respond(request):
        requests.append(request)
        return httpx.Response(204)

    media = ParsedMedia(event="media.scrobble", title="Example", username="casey", media_type="movie")
    provider_error = "raw private tracker error"
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        assert await notifier.send_token_expiry_alert("Trakt", "details", "/auth/trakt", client=client)
        assert await notifier.send_failure_alert(media, "Trakt", provider_error, "casey", client=client)
        assert not await notifier.send_failure_alert(media, "Trakt", provider_error, "casey", client=client)

        now[0] = 1_800
        assert await notifier.send_failure_alert(media, "Trakt", provider_error, "casey", client=client)
        assert not await notifier.send_token_expiry_alert("trakt", "details", "/auth/trakt", client=client)
        assert len(requests) == 3

        now[0] = 86_400
        assert await notifier.send_token_expiry_alert("trakt", "details", "/auth/trakt", client=client)

    assert all(provider_error.encode() not in request.content for request in requests)
    assert provider_error not in caplog.text


@pytest.mark.asyncio
async def test_token_alert_releases_in_flight_service_after_cancellation():
    overrides = {"notification_routes": {"token_expiry": {"destinations": ["discord"]}}}
    notifier = Notifier(DeliveryConfig, settings=SimpleNamespace(get_custom_notifications=lambda: overrides))
    started = asyncio.Event()
    blocker = asyncio.Event()

    async def respond(request):
        started.set()
        await blocker.wait()
        return httpx.Response(204)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        task = asyncio.create_task(notifier.send_token_expiry_alert("Trakt", "details", "/auth/trakt", client=client))
        await asyncio.wait_for(started.wait(), timeout=2)
        assert not await notifier.send_token_expiry_alert("trakt", "details", "/auth/trakt", client=client)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        blocker.set()
        assert await notifier.send_token_expiry_alert("trakt", "details", "/auth/trakt", client=client)


@pytest.mark.asyncio
@pytest.mark.parametrize("reauth_url", [None, "/auth/simkl", "javascript:alert(1)"])
async def test_token_alert_without_safe_external_url_uses_manual_instructions(reauth_url):
    overrides = {
        "notification_routes": {
            "token_expiry": {"destinations": ["discord", "telegram", "ntfy", "pushover", "matrix", "gotify"]}
        }
    }
    notifier = Notifier(DeliveryConfig, settings=SimpleNamespace(get_custom_notifications=lambda: overrides))
    requests = []

    async def respond(request):
        requests.append(request)
        return httpx.Response(200)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        assert await notifier.send_token_expiry_alert("Simkl", "refresh failed", reauth_url, client=client)

    assert len(requests) == 6
    assert all(b"localhost" not in request.content for request in requests)
    assert any(b"Settings" in request.content for request in requests)
    pushover = next(request for request in requests if "pushover" in request.url.host)
    assert b"url=" not in pushover.content
