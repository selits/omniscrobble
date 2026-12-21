"""Focused parser and webhook integration tests for Jellyfin and Emby."""

from unittest.mock import AsyncMock, patch

import pytest

from tests.helpers import (
    _ensure_servers_enabled_for_tests,  # noqa: F401
    make_async_test_client,
)

pytestmark = pytest.mark.usefixtures("_ensure_servers_enabled_for_tests")


@pytest.mark.asyncio
async def test_jellyfin_parser_and_webhook(runtime):
    from app.jellyfin_parser import parse_jellyfin_webhook

    client = make_async_test_client(runtime.app)

    # Info GET endpoint
    info_res = await client.get("/webhook/jellyfin")
    assert info_res.status_code == 200
    assert "Jellyfin" in info_res.json()["instructions"]

    # 1. Movie playback start
    jf_movie_payload = {
        "NotificationType": "PlaybackStart",
        "NotificationUsername": "selits",
        "ItemType": "Movie",
        "Name": "Oppenheimer",
        "Year": 2023,
        "RunTimeTicks": 108000000000,  # 180 min
        "PlaybackPositionTicks": 10800000000,  # 10%
        "Provider_Ids": {"Imdb": "tt15398776", "Tmdb": "872585"},
        "DeviceName": "Living Room Shield",
        "Client": "Jellyfin AndroidTV",
    }

    parsed = parse_jellyfin_webhook(jf_movie_payload)
    assert parsed is not None
    assert parsed.event == "media.play"
    assert parsed.server_type == "jellyfin"
    assert parsed.media_type == "movie"
    assert parsed.title == "Oppenheimer"
    assert parsed.year == 2023
    assert parsed.ids["imdb"] == "tt15398776"
    assert parsed.ids["tmdb"] == 872585
    assert abs(parsed.progress - 10.0) < 0.1

    # Post to /webhook/jellyfin
    with (
        patch.object(runtime.trakt, "is_authenticated", return_value=True),
        patch.object(runtime.trakt, "scrobble_start", new_callable=AsyncMock) as mock_start,
    ):
        mock_start.return_value = {"action": "start"}
        res = await client.post("/webhook/jellyfin", json=jf_movie_payload)
        assert res.status_code == 200
        assert res.json()["action"] == "scrobble_start"

    # 2. Episode playback stop at 85% (scrobble_stop)
    jf_ep_payload = {
        "NotificationType": "PlaybackStop",
        "NotificationUsername": "selits",
        "ItemType": "Episode",
        "SeriesName": "Succession",
        "Name": "Connor's Wedding",
        "SeasonNumber": 4,
        "EpisodeNumber": 3,
        "Year": 2023,
        "RunTimeTicks": 36000000000,
        "PlaybackPositionTicks": 30600000000,  # 85%
        "Provider_Ids": {"Imdb": "tt22216852", "Tvdb": "80349"},
        "DeviceName": "Bedroom Roku",
    }

    parsed_ep = parse_jellyfin_webhook(jf_ep_payload)
    assert parsed_ep is not None
    assert parsed_ep.event == "media.stop"
    assert parsed_ep.server_type == "jellyfin"
    assert parsed_ep.media_type == "episode"
    assert parsed_ep.show_title == "Succession"
    assert parsed_ep.season == 4
    assert parsed_ep.episode == 3
    assert parsed_ep.year == 2023
    assert parsed_ep.show_year is None
    assert abs(parsed_ep.progress - 85.0) < 0.1

    jf_ep_with_series_year = {**jf_ep_payload, "SeriesProductionYear": 2018}
    parsed_ep_series_year = parse_jellyfin_webhook(jf_ep_with_series_year)
    assert parsed_ep_series_year is not None
    assert parsed_ep_series_year.year == 2023
    assert parsed_ep_series_year.show_year == 2018

    with (
        patch.object(runtime.trakt, "is_authenticated", return_value=True),
        patch.object(runtime.trakt, "scrobble_stop", new_callable=AsyncMock) as mock_stop,
        patch.object(runtime.notifier, "dispatch", new_callable=AsyncMock),
    ):
        mock_stop.return_value = {"action": "scrobble"}
        res = await client.post("/webhook/jellyfin", json=jf_ep_payload)
        assert res.status_code == 200
        assert res.json()["action"] == "scrobble_stop"

    # 3. UserDataSaved rating event
    jf_rate_payload = {
        "NotificationType": "UserDataSaved",
        "NotificationUsername": "selits",
        "ItemType": "Movie",
        "Name": "Inception",
        "Year": 2010,
        "UserData": {"IsFavorite": True},
        "Provider_Ids": {"Imdb": "tt1375666"},
    }
    parsed_rate = parse_jellyfin_webhook(jf_rate_payload)
    assert parsed_rate is not None
    assert parsed_rate.event == "media.rate"
    assert parsed_rate.rating == 10

    # 4. User filtering
    parsed_ignored = parse_jellyfin_webhook(jf_ep_payload, allowed_users=["other_user"])
    assert parsed_ignored is None


@pytest.mark.asyncio
async def test_emby_parser_and_webhook(runtime):
    from app.emby_parser import parse_emby_webhook

    client = make_async_test_client(runtime.app)

    premature = parse_emby_webhook(
        {
            "Event": "playback.scrobble",
            "User": {"Name": "selits"},
            "Item": {"Type": "Movie", "Name": "Example", "RunTimeTicks": 1030000000},
            "PlaybackInfo": {"PositionTicks": 824000000},
        }
    )
    assert premature is not None and premature.progress == pytest.approx(80.0)

    # Info GET endpoint
    info_res = await client.get("/webhook/emby")
    assert info_res.status_code == 200
    assert "Emby" in info_res.json()["instructions"]

    # 1. Movie playback pause
    emby_payload = {
        "Event": "playback.pause",
        "User": {"Name": "selits"},
        "Item": {
            "Type": "Movie",
            "Name": "Interstellar",
            "ProductionYear": 2014,
            "RunTimeTicks": 101400000000,
            "ProviderIds": {"Imdb": "tt0816692", "Tmdb": "157336"},
        },
        "PlaybackInfo": {
            "PositionTicks": 20280000000,  # 20%
            "DeviceName": "Living Room TV",
        },
    }

    parsed = parse_emby_webhook(emby_payload)
    assert parsed is not None
    assert parsed.event == "media.pause"
    assert parsed.server_type == "emby"
    assert parsed.media_type == "movie"
    assert parsed.title == "Interstellar"
    assert parsed.year == 2014
    assert parsed.ids["imdb"] == "tt0816692"
    assert parsed.ids["tmdb"] == 157336
    assert abs(parsed.progress - 20.0) < 0.1

    # Null PremiereDate is valid when ProductionYear is absent.
    null_premiere = {
        "Event": "playback.start",
        "Item": {"Type": "Movie", "Name": "Unknown Year", "ProductionYear": None, "PremiereDate": None},
    }
    assert parse_emby_webhook(null_premiere).year is None

    with (
        patch.object(runtime.trakt, "is_authenticated", return_value=True),
        patch.object(runtime.trakt, "scrobble_pause", new_callable=AsyncMock) as mock_pause,
    ):
        mock_pause.return_value = {"action": "pause"}
        res = await client.post("/webhook/emby", json=emby_payload)
        assert res.status_code == 200
        assert res.json()["action"] == "scrobble_pause"

    # 2. Episode playback stop at 95%
    emby_ep_payload = {
        "Event": "playback.stop",
        "User": {"Name": "selits"},
        "Item": {
            "Type": "Episode",
            "Name": "Pilot",
            "SeriesName": "Breaking Bad",
            "ParentIndexNumber": 1,
            "IndexNumber": 1,
            "ProductionYear": 2008,
            "RunTimeTicks": 34800000000,
            "ProviderIds": {"Tvdb": "81189"},
        },
        "PlaybackInfo": {
            "PositionTicks": 33060000000,  # 95%
            "DeviceName": "iPad",
        },
    }

    parsed_ep = parse_emby_webhook(emby_ep_payload)
    assert parsed_ep is not None
    assert parsed_ep.event == "media.stop"
    assert parsed_ep.server_type == "emby"
    assert parsed_ep.season == 1
    assert parsed_ep.episode == 1
    assert parsed_ep.show_title == "Breaking Bad"
    assert parsed_ep.year == 2008
    assert parsed_ep.show_year is None

    emby_ep_with_series_year = {
        **emby_ep_payload,
        "Item": {**emby_ep_payload["Item"], "ProductionYear": 2009, "SeriesProductionYear": 2008},
    }
    parsed_ep_series_year = parse_emby_webhook(emby_ep_with_series_year)
    assert parsed_ep_series_year is not None
    assert parsed_ep_series_year.year == 2009
    assert parsed_ep_series_year.show_year == 2008

    with (
        patch.object(runtime.trakt, "is_authenticated", return_value=True),
        patch.object(runtime.trakt, "scrobble_stop", new_callable=AsyncMock) as mock_stop,
        patch.object(runtime.notifier, "dispatch", new_callable=AsyncMock),
    ):
        mock_stop.return_value = {"action": "scrobble"}
        res = await client.post("/webhook/emby", json=emby_ep_payload)
        assert res.status_code == 200
        assert res.json()["action"] == "scrobble_stop"

    # 3. Rating event: item.rate
    emby_rate_payload = {
        "Event": "item.rate",
        "User": {"Name": "selits"},
        "Item": {
            "Type": "Movie",
            "Name": "Arrival",
            "ProductionYear": 2016,
            "ProviderIds": {"Imdb": "tt2543164"},
        },
        "UserRating": 9,
    }
    parsed_rate = parse_emby_webhook(emby_rate_payload)
    assert parsed_rate is not None
    assert parsed_rate.event == "media.rate"
    assert parsed_rate.rating == 9


@pytest.mark.asyncio
async def test_listen_mode_reports_new_transport_outcomes_without_payload(runtime, monkeypatch):
    from datetime import datetime

    monkeypatch.setattr(runtime.config, "WEBHOOK_SECRET", "listen-fixture")
    admin = {"x-webhook-secret": "listen-fixture"}
    async with make_async_test_client(runtime.app) as client:
        assert (await client.get("/api/debug/listen-status")).status_code == 403
        opened = await client.get("/api/debug/listen-status", headers=admin)
        cursor = opened.json()["cursor"]
        assert opened.json()["attempt"] is None

        assert (await client.post("/webhook?token=bad-fixture-secret", json={})).status_code == 401
        rejected = (await client.get(f"/api/debug/listen-status?after={cursor}", headers=admin)).json()
        assert rejected["attempt"]["http_status"] == 401
        assert rejected["attempt"]["outcome"] == "auth_rejected"
        assert "bad-fixture-secret" not in str(rejected)

        runtime.settings_mgr.set_server_enabled("jellyfin", False)
        disabled = await client.post("/webhook/jellyfin", headers=admin, content="invalid")
        assert disabled.status_code == 200
        ignored = (await client.get(f"/api/debug/listen-status?after={rejected['cursor']}", headers=admin)).json()
        assert ignored["attempt"]["outcome"] == "disabled"
        assert ignored["attempt"]["endpoint"] == "/webhook/jellyfin"
        assert datetime.fromisoformat(ignored["attempt"]["timestamp"]).utcoffset().total_seconds() == 0

        payload = {
            "event": "media.play",
            "Account": {"title": "fixture"},
            "Metadata": {"type": "movie", "title": "Listen Mode fixture", "duration": 1_000_000, "viewOffset": 20_000},
        }
        with (
            patch.object(runtime.trakt, "is_authenticated", return_value=True),
            patch.object(runtime.trakt, "scrobble_start", new=AsyncMock(return_value={"action": "start"})),
        ):
            accepted = await client.post("/webhook", headers=admin, json=payload)
        assert accepted.status_code == 200
        received = (await client.get(f"/api/debug/listen-status?after={ignored['cursor']}", headers=admin)).json()
        assert received["attempt"]["outcome"] == "received"
        assert set(received["attempt"]) == {"source", "endpoint", "http_status", "outcome", "timestamp"}
        assert (await client.get("/api/debug/listen-status?demo=true", headers=admin)).json()["attempt"] is None


@pytest.mark.asyncio
async def test_disabled_plex_webhook_does_not_read_body(runtime, monkeypatch):
    secret = "fixture-body-limit-secret"
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", secret)
    runtime.settings_mgr.set_server_enabled("plex", False)

    async def unread_body():
        pytest.fail("A disabled listener read the body")
        yield b""

    async with make_async_test_client(runtime.app) as client:
        response = await client.post("/webhook", content=unread_body(), headers={"x-webhook-secret": secret})

    assert response.status_code == 200
    assert response.json()["status"] == "ignored"


@pytest.mark.asyncio
@pytest.mark.parametrize("multipart", [False, True], ids=["json", "chunked-multipart"])
async def test_oversized_plex_webhook_records_metrics_and_listener_outcome(runtime, monkeypatch, multipart):
    secret = "fixture-body-limit-secret"
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", secret)
    runtime.settings_mgr.set_server_enabled("plex", True)
    before = runtime.metrics_registry.requests_total.get(("webhook", 413), 0)

    async def multipart_body():
        yield b'--fixture\r\nContent-Disposition: form-data; name="payload"; filename="event.json"\r\n\r\n'
        yield b'{"title":"'
        for _ in range(16):
            yield b"x" * (64 * 1024)
        yield b'"}\r\n--fixture--\r\n'

    if multipart:
        body = multipart_body()
        content_type = "multipart/form-data; boundary=fixture"
    else:
        body = b"x" * (1024 * 1024 + 1)
        content_type = "application/json"

    async with make_async_test_client(runtime.app) as client:
        admin = {"x-webhook-secret": secret}
        opened = await client.get("/api/debug/listen-status", headers=admin)
        cursor = opened.json()["cursor"]
        response = await client.post(
            "/webhook",
            content=body,
            headers={**admin, "content-type": content_type},
        )
        attempt = (await client.get(f"/api/debug/listen-status?after={cursor}", headers=admin)).json()["attempt"]

    assert response.status_code == 413
    assert runtime.metrics_registry.requests_total[("webhook", 413)] == before + 1
    assert attempt["http_status"] == 413
    assert attempt["outcome"] == "payload_too_large"


@pytest.mark.asyncio
@pytest.mark.parametrize("server", ["jellyfin", "emby"])
@pytest.mark.parametrize("evidence", ["missing_position", "missing_duration", "explicit_zero"])
async def test_webhook_stop_recovers_only_missing_playback_evidence(runtime, monkeypatch, server, evidence):
    from tests.helpers import drain_runtime_tasks

    runtime.settings_mgr.update_rules_settings({"movie_scrobble_threshold": 90})
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.trakt, "scrobble_start", AsyncMock(return_value={"action": "start"}))
    stop = AsyncMock(return_value={"action": "scrobble"})
    monkeypatch.setattr(runtime.trakt, "scrobble_stop", stop)
    monkeypatch.setattr(runtime, "execute_multi_tracker_dispatch", AsyncMock())

    def body(start, duration, position):
        source = {
            "ServerId": "fixture-server",
            "UserId": "fixture-user",
            "PlaySessionId": "fixture-session",
            "User": {"Name": "selits"},
            "Item": {"Type": "Movie", "Name": "Fixture film", "Id": "fixture-item"},
        }
        if server == "jellyfin":
            source["NotificationType"] = "PlaybackStart" if start else "PlaybackStop"
            if duration is not None:
                source["RunTimeTicks"] = duration
            if position is not None:
                source["PlaybackPositionTicks"] = position
        else:
            source["Event"] = "playback.start" if start else "playback.stop"
            if duration is not None:
                source["Item"]["RunTimeTicks"] = duration
            if position is not None:
                source["PlaybackInfo"] = {"PositionTicks": position}
        return source

    duration = 10_000_000_000
    position = 9_500_000_000
    async with make_async_test_client(runtime.app) as client:
        opened = await client.post(f"/webhook/{server}", json=body(True, duration, position))
        assert opened.json()["action"] == "scrobble_start"
        closed = await client.post(
            f"/webhook/{server}",
            json=body(
                False,
                None if evidence == "missing_duration" else duration,
                {"missing_position": None, "missing_duration": position, "explicit_zero": 0}[evidence],
            ),
        )
        await drain_runtime_tasks(runtime)

    assert runtime.playback_mgr.get_active_count() == 0
    if evidence == "explicit_zero":
        assert closed.json()["action"] == "playback_stopped"
        assert stop.call_args.args[0]["progress"] == 0
    else:
        assert closed.json()["action"] == "scrobble_stop"
        assert stop.call_args.args[0]["progress"] == 95
