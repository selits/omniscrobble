import io
import json
import zipfile
from datetime import datetime, timezone
from unittest.mock import AsyncMock

import httpx
import pytest

from app.plex_parser import ParsedMedia
from app.services.analytics_manager import AnalyticsManager
from app.services.incognito_manager import PlaybackSessionIdentity
from app.services.retained_activity import ACTIVITY_SESSION_KEY


def _event(event_id, *, user, server, title, shared, timestamp="2025-01-02 20:00:00"):
    return {
        "event_id": event_id,
        "operation_id": event_id,
        "timestamp": timestamp,
        "user": user,
        "server": server,
        "action": "mark_watched",
        "title": title,
        "type": "movie",
        "duration_ms": 7_200_000,
        "cowatch_status": {"synced": shared},
        "tracker_delivery": {"trakt": "success"},
        "delivery_status": "success",
        "player": "Living Room",
    }


@pytest.mark.asyncio
async def test_admin_activity_csv_applies_filters_and_escapes_unicode(tmp_path, monkeypatch, runtime):

    events_file = tmp_path / "events.json"
    events_file.write_text(
        json.dumps(
            [
                _event("one", user="alice", server="Plex", title='Café, "film"', shared=False),
                _event("two", user="bob", server="Jellyfin", title="Shared title", shared=True),
                _event(
                    "formula", user="alice", server="Plex", title='=HYPERLINK("https://example.invalid")', shared=False
                ),
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        runtime,
        "analytics_mgr",
        AnalyticsManager(events_file=events_file, stats_file=tmp_path / "stats.json", config=runtime.Config),
    )
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "admin_secret")
    transport = httpx.ASGITransport(app=runtime.app)

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        denied = await client.get("/api/analytics/export?format=csv&kind=activity")
        response = await client.get(
            "/api/analytics/export?token=admin_secret&format=csv&kind=activity&start_date=2025-01-01&end_date=2025-01-31&profile=alice&server=Plex&tracker=trakt&viewing=solo"
        )

    assert denied.status_code == 401
    assert response.status_code == 200
    assert 'Café, ""film""' in response.text
    assert "'=HYPERLINK" in response.text
    assert "Shared title" not in response.text
    assert "Content-Disposition" in response.headers


@pytest.mark.asyncio
async def test_retained_activity_disclosure_omits_private_viewing(monkeypatch, runtime):
    manager = runtime.incognito_mgr
    now = manager._clock()
    manager.activate_pause("global")
    manager.decide_viewing(
        PlaybackSessionIdentity("plex", "server-a", "account-a", "private-session"),
        owner_id=None,
        started_at=now + 10,
        ended_at=now + 20,
        media_type="movie",
        canonical_ids={"tmdb": 42},
    )
    manager.resume_pause("global")
    private_event = _event(
        "private-event",
        user="alice",
        server="Plex",
        title="Private Film",
        shared=False,
        timestamp=datetime.fromtimestamp(now + 15, timezone.utc).isoformat(),
    )
    private_event["media_payload"] = {"media_type": "movie", "ids": {"tmdb": 42}}
    earlier = {
        **private_event,
        "event_id": "earlier",
        "title": "Earlier Public Watch",
        "timestamp": datetime.fromtimestamp(now - 60, timezone.utc).isoformat(),
    }
    rating = {**private_event, "event_id": "rating", "event": "media.rate", "action": "rate", "title": "Public Rating"}
    late = {
        **private_event,
        "event_id": "late-unverified",
        "title": "Late Private Film",
        "timestamp": datetime.fromtimestamp(now + 60, timezone.utc).isoformat(),
    }
    runtime.recent_events.extend([private_event, earlier, late, rating])
    rewatch_identity = PlaybackSessionIdentity("jellyfin", "server-a", "account-a", "verified-rewatch")
    assert (
        manager.decide_viewing(
            rewatch_identity,
            owner_id=None,
            started_at=now + 120,
            ended_at=now + 180,
            media_type="movie",
            canonical_ids={"tmdb": 42},
        ).decision
        == "allowed"
    )
    rewatch_id = runtime.log_event(
        ParsedMedia(
            event="media.scrobble",
            username="alice",
            media_type="movie",
            title="Verified Rewatch",
            server_type="jellyfin",
            rating_key="item-a",
            ids={"tmdb": 42},
            raw_payload={"ServerId": "server-a", "UserId": "account-a", "PlaySessionId": "verified-rewatch"},
        ),
        "mark_watched",
        {"status": "ok"},
    )
    assert runtime.recent_events[0][ACTIVITY_SESSION_KEY] == rewatch_identity.key_and_confidence()[0]
    runtime.recent_events[0]["timestamp"] = datetime.fromtimestamp(now + 180, timezone.utc).isoformat()
    runtime.save_recent_events()
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "admin_secret")
    monkeypatch.setattr(runtime, "get_cached_trakt_profile", AsyncMock(return_value=None))
    monkeypatch.setattr(runtime.reverse_sync_mgr, "get_status", AsyncMock(return_value={}))
    monkeypatch.setattr(runtime.arr_bridge, "get_ecosystem_status", AsyncMock(return_value={}))
    monkeypatch.setattr(runtime.arr_bridge, "get_status", AsyncMock(return_value={}))
    monkeypatch.setattr(runtime.multi_tracker, "get_status", AsyncMock(return_value={}))
    transport = httpx.ASGITransport(app=runtime.app)

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        for path in ("/api/events", "/"):
            response = await client.get(path)
            assert response.status_code == 200
            assert "Earlier Public Watch" in response.text
            assert "Private Film" not in response.text
        page = await client.get("/api/events?limit=1")
        assert page.json()["total"] == 3
        assert page.json()["events"][0]["title"].startswith("Verified Rewatch")
        headers = {"x-webhook-secret": "admin_secret"}
        admin_page = await client.get("/api/events", headers=headers)
        assert ACTIVITY_SESSION_KEY not in admin_page.text
        activity = await client.get("/api/analytics/export?format=csv&kind=activity", headers=headers)
        assert activity.status_code == 200
        assert "Private Film" not in activity.text
        assert "Earlier Public Watch" in activity.text
        assert "Public Rating" in activity.text
        summary = await client.get("/api/analytics/export?format=json&kind=summary", headers=headers)
        assert summary.status_code == 200
        assert summary.json()["summary"]["total_scrobbles"] == 2
        response = await client.get("/api/backup", headers=headers)
        assert response.status_code == 200
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            archived = json.loads(archive.read("data/events.json"))
        assert [event["event_id"] for event in archived] == [rewatch_id, "earlier", "rating"]

    digest = runtime.digest_mgr.generate_digest_stats()
    assert digest["total_scrobbles"] == 2
    assert digest["top_media"] == ["Verified Rewatch (N/A)", "Earlier Public Watch"]
    raw_ids = {event["event_id"] for event in json.loads(runtime.EVENTS_FILE.read_text(encoding="utf-8"))}
    assert {"private-event", "late-unverified"} <= raw_ids


@pytest.mark.asyncio
async def test_json_summary_export_uses_filtered_dashboard_calculation(tmp_path, monkeypatch, runtime):

    events_file = tmp_path / "events.json"
    events_file.write_text(
        json.dumps(
            [
                _event("one", user="alice", server="Plex", title="Arrival", shared=False),
                _event("two", user="bob", server="Jellyfin", title="Dune", shared=True),
            ]
        ),
        encoding="utf-8",
    )
    analytics = AnalyticsManager(events_file=events_file, stats_file=tmp_path / "stats.json", config=runtime.Config)
    monkeypatch.setattr(runtime, "analytics_mgr", analytics)
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "admin_secret")
    monkeypatch.setattr(runtime.Config, "PLEX_ALLOWED_USERS", ["alice", "bob"])
    transport = httpx.ASGITransport(app=runtime.app)

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get(
            "/api/analytics/export?token=admin_secret&format=json&kind=summary&profile=alice&media_type=movie&viewing=solo"
        )
        dashboard_response = await client.get(
            "/api/analytics/summary?token=admin_secret&profile=alice&media_type=movie&viewing=solo"
        )

    assert response.status_code == 200
    data = response.json()
    assert data["schema_version"] == 1
    assert data["filters"]["profile"] == "alice"
    assert data["summary"]["total_scrobbles"] == 1
    assert data["summary"]["movies_watched"] == 1
    assert "server local time" in data["timestamp_semantics"]
    assert dashboard_response.status_code == 200
    assert data["summary"]["total_scrobbles"] == dashboard_response.json()["total_scrobbles"]
