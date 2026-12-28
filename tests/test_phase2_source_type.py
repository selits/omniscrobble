from __future__ import annotations

import httpx
import pytest

from app.application import create_production_app
from app.services.retained_activity import classify_event_source_type, project_dashboard_activity
from tests.test_composition import owned_config


def test_classify_event_source_type():
    assert classify_event_source_type("media.scrobble", server="tautulli", has_active_session=False) == "stream"
    assert classify_event_source_type("media.stop", server="plex", has_active_session=False) == "stream"
    assert classify_event_source_type("media.play", server="jellyfin", has_active_session=False) == "stream"
    assert classify_event_source_type("media.scrobble", server="plex", has_active_session=True) == "stream"
    assert classify_event_source_type("media.scrobble", server="plex", has_active_session=False) == "manual_reconcile"
    assert classify_event_source_type("manual.scrobble", server="plex", has_active_session=False) == "manual_reconcile"
    assert classify_event_source_type("reconciliation", server="plex", has_active_session=False) == "manual_reconcile"
    assert classify_event_source_type("media.rate", server="plex", has_active_session=False) is None
    assert classify_event_source_type("library.new", server="plex", has_active_session=False) is None


def test_project_dashboard_activity_whitelists_source_type():
    stream_row = project_dashboard_activity(
        {"event": "media.scrobble", "source_type": "stream", "user": "alice"},
        member=False,
        mask_username=lambda u: "a***",
    )
    assert stream_row["source_type"] == "stream"

    reconcile_row = project_dashboard_activity(
        {"event": "media.scrobble", "source_type": "manual_reconcile", "user": "alice"},
        member=True,
        mask_username=lambda u: "a***",
    )
    assert reconcile_row["source_type"] == "manual_reconcile"

    legacy_row = project_dashboard_activity(
        {"event": "media.scrobble", "user": "alice"},
        member=False,
        mask_username=lambda u: "a***",
    )
    assert legacy_row["source_type"] is None

    invalid_row = project_dashboard_activity(
        {"event": "media.scrobble", "source_type": "arbitrary", "user": "alice"},
        member=False,
        mask_username=lambda u: "a***",
    )
    assert invalid_row["source_type"] is None


@pytest.mark.asyncio
async def test_api_events_filters_by_source_type(tmp_path):
    cfg = owned_config(tmp_path)
    cfg.WEBHOOK_SECRET = "secret-admin"
    app = create_production_app(cfg, version="4.4.3")
    runtime = app.state.runtime
    runtime.recent_events.clear()
    runtime.recent_events.appendleft(
        {"event_id": "1", "title": "Played Ep", "source_type": "stream", "user": "alice", "event": "media.scrobble"}
    )
    runtime.recent_events.appendleft(
        {
            "event_id": "2",
            "title": "Marked Ep",
            "source_type": "manual_reconcile",
            "user": "alice",
            "event": "media.scrobble",
        }
    )
    runtime.recent_events.appendleft(
        {"event_id": "3", "title": "Legacy Ep", "user": "alice", "event": "media.scrobble"}
    )
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            headers = {"x-webhook-secret": "secret-admin"}
            all_res = (await client.get("/api/events", headers=headers)).json()
            assert all_res["total"] == 3
            legacy = next(ev for ev in all_res["events"] if ev["event_id"] == "3")
            assert legacy["source_type"] is None

            stream_res = (await client.get("/api/events?source_type=stream", headers=headers)).json()
            assert [ev["title"] for ev in stream_res["events"]] == ["Played Ep"]

            reconcile_res = (await client.get("/api/events?source_type=manual_reconcile", headers=headers)).json()
            assert [ev["title"] for ev in reconcile_res["events"]] == ["Marked Ep"]
    finally:
        await runtime.aclose()
