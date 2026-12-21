"""Tests for confirmed post-response Trakt primary and partner delivery logging."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from app.plex_parser import ParsedMedia


def _sample_episode(*, username: str = "primary_user") -> ParsedMedia:
    return ParsedMedia(
        event="media.scrobble",
        username=username,
        media_type="episode",
        title="Episode Title",
        show_title="Test Show",
        season=1,
        episode=2,
        progress=95.0,
        duration_ms=2_700_000,
        ids={"tvdb": "12345"},
        show_ids={"tvdb": "67890"},
    )


def _mock_partner_client(*, authenticated: bool = True, reauth: bool = False, response=None, status: int = 200):
    client = MagicMock()
    client.is_authenticated.return_value = authenticated
    client._reauth_required = reauth
    client.last_http_status = status
    client.sync_history = AsyncMock(return_value=response if response is not None else {"added": {"episodes": 1}})
    client.sync_ratings = AsyncMock(return_value=response if response is not None else {"added": {"episodes": 1}})
    return client


@pytest.mark.asyncio
async def test_primary_and_partner_watch_mark_log_confirmed_outcomes_without_optimistic_info(runtime, caplog):
    parsed = _sample_episode()
    runtime.trakt.is_authenticated = lambda: True
    runtime.trakt.last_http_status = 201
    runtime.trakt.scrobble = AsyncMock(return_value={"action": "scrobble", "status": 201})
    runtime.trakt.sync_history = AsyncMock(return_value={"added": {"episodes": 1}})

    partner = _mock_partner_client(status=200, response={"added": {"episodes": 1}})
    orig_get_client = runtime.user_mgr.get_client
    runtime.user_mgr.get_client = lambda user: partner if user == "partner_acct" else orig_get_client(user)

    with caplog.at_level("INFO"):
        runtime._media_event_processor()._log_trakt_delivery(
            "watch-mark",
            parsed.title,
            scope="primary",
            account=parsed.username,
            result={"added": {"episodes": 1}},
            client=runtime.trakt,
        )
        outcome = await runtime.execute_cowatch_sync(
            parsed,
            "mark_watched",
            targets=["partner_acct"],
            selected_trackers=["trakt"],
        )

    assert outcome == "success"
    assert "Marking as watched in Trakt" not in caplog.text
    assert "Trakt watch-mark delivered (scope=primary account=primary_user http_status=201)" in caplog.text
    assert "Trakt watch-mark delivered (scope=partner account=@partner_acct http_status=200)" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("status_code", [401, 404])
async def test_partner_trakt_http_error_logs_warning_and_skips_success_metric(runtime, caplog, status_code):
    parsed = _sample_episode()
    partner = _mock_partner_client(
        status=status_code,
        response={"status": status_code, "error": f"HTTP {status_code} rejected"},
    )
    orig_get_client = runtime.user_mgr.get_client
    runtime.user_mgr.get_client = lambda user: partner if user == "partner_acct" else orig_get_client(user)

    before_success = runtime.metrics_registry.cowatch_total.get("success", 0)
    with caplog.at_level("INFO"):
        await runtime.execute_cowatch_sync(
            parsed,
            "mark_watched",
            targets=["partner_acct"],
            selected_trackers=["trakt"],
        )

    assert runtime.metrics_registry.cowatch_total.get("success", 0) == before_success
    assert "Trakt watch-mark delivered (scope=partner" not in caplog.text
    assert "Household sync triggering for profile @partner_acct" not in caplog.text
    assert f"http_status={status_code}" in caplog.text
    assert any(rec.levelname in {"WARNING", "ERROR"} and "partner_acct" in rec.getMessage() for rec in caplog.records)


@pytest.mark.asyncio
async def test_partner_missing_token_logs_explicit_skip_queue_reason(runtime, caplog):
    parsed = _sample_episode()
    unauth_partner = _mock_partner_client(authenticated=False, reauth=False)
    orig_get_client = runtime.user_mgr.get_client
    runtime.user_mgr.get_client = lambda user: unauth_partner if user == "partner_acct" else orig_get_client(user)

    with caplog.at_level("INFO"):
        await runtime.execute_cowatch_sync(
            parsed,
            "mark_watched",
            targets=["partner_acct"],
            selected_trackers=["trakt"],
        )

    assert "reason=missing_token" in caplog.text
    assert "Trakt watch-mark delivered (scope=partner" not in caplog.text
    assert unauth_partner.sync_history.await_count == 0


@pytest.mark.asyncio
async def test_partner_rating_logs_post_response_without_optimistic_trigger(runtime, caplog):
    parsed = _sample_episode().model_copy(update={"event": "media.rate", "rating": 9})
    partner = _mock_partner_client(status=200, response={"added": {"episodes": 1}})
    orig_get_client = runtime.user_mgr.get_client
    runtime.user_mgr.get_client = lambda user: partner if user == "partner_acct" else orig_get_client(user)

    with caplog.at_level("INFO"):
        outcome = await runtime.execute_cowatch_sync(
            parsed,
            "rate",
            targets=["partner_acct"],
            selected_trackers=["trakt"],
        )

    assert outcome == "success"
    assert "Household sync triggering for profile" not in caplog.text
    assert "Trakt rating delivered (scope=partner account=@partner_acct http_status=200)" in caplog.text


@pytest.mark.asyncio
async def test_primary_transient_rating_error_logs_queued_not_failed(runtime, caplog):
    parsed = _sample_episode().model_copy(update={"event": "media.rate", "rating": 8})
    runtime.trakt.is_authenticated = lambda: True
    runtime.trakt.last_http_status = 503
    runtime.trakt.sync_ratings = AsyncMock(return_value={"status": 503, "error": "Service unavailable"})

    processor = runtime._media_event_processor()
    with caplog.at_level("INFO"):
        await processor.process_media_event(parsed, endpoint_name="webhook")

    assert "Trakt rating queued (scope=primary account=primary_user http_status=503)" in caplog.text
    assert "Trakt rating failed" not in caplog.text
