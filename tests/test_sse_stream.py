"""Unit, authorization, Incognito isolation, and lifecycle tests for SSE EventBus and /api/stream."""

from __future__ import annotations

import asyncio
import json
import socket
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
import pytest
import uvicorn

from app.application import create_production_app
from app.dependencies import ApplicationServices
from app.main import APP_VERSION
from app.plex_parser import ParsedMedia
from app.routes.stream import create_router as create_stream_router
from app.services.event_bus import EventBus, StreamCapacityError, StreamScope
from tests.helpers import make_async_test_client
from tests.test_composition import owned_config


@asynccontextmanager
async def _live_server(app) -> AsyncIterator[str]:
    """Run an ephemeral Uvicorn HTTP server on 127.0.0.1:0 for true chunked SSE tests."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_config=None, log_level=None, lifespan="off")
    )
    task = asyncio.create_task(server.serve(sockets=[sock]))
    while not server.started:
        await asyncio.sleep(0.01)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        runtime = getattr(app.state, "runtime", None)
        if runtime is not None:
            await runtime.aclose()
        await asyncio.wait_for(task, timeout=5.0)


async def _read_sse_events(
    lines: AsyncIterator[str],
    *,
    count: int,
    timeout: float = 3.0,
) -> list[dict[str, object]]:
    """Read `count` parsed SSE frames from a persistent aiter_lines() iterator."""
    frames: list[dict[str, object]] = []
    event_id: str | None = None
    event_name = "message"
    data_lines: list[str] = []

    async def _consume() -> None:
        nonlocal event_id, event_name, data_lines
        async for line in lines:
            if line == "":
                if data_lines or event_name != "message" or event_id is not None:
                    raw_data = "\n".join(data_lines)
                    try:
                        parsed_data = json.loads(raw_data) if raw_data else {}
                    except json.JSONDecodeError:
                        parsed_data = raw_data
                    frames.append({"id": event_id, "event": event_name, "data": parsed_data})
                    event_id = None
                    event_name = "message"
                    data_lines = []
                    if len(frames) >= count:
                        return
                continue
            if line.startswith(":"):
                continue
            field, _, value = line.partition(":")
            if value.startswith(" "):
                value = value[1:]
            if field == "id":
                event_id = value
            elif field == "event":
                event_name = value
            elif field == "data":
                data_lines.append(value)

    await asyncio.wait_for(_consume(), timeout=timeout)
    return frames


@pytest.mark.asyncio
async def test_event_bus_subscribe_publish_backpressure_and_capacity() -> None:
    bus = EventBus(max_queue_size=2, max_subscribers=2)
    sub_admin = bus.subscribe(StreamScope(role="admin"))
    sub_member = bus.subscribe(StreamScope(role="member", username="alice", privacy_owner_id="owner-alice"))
    assert bus.subscriber_count == 2

    with pytest.raises(StreamCapacityError):
        bus.subscribe(StreamScope(role="public"))

    assert bus.publish("queue", {"action": "updated"}, audience="admin") == 1
    assert bus.publish("activity", {"action": "updated"}, audience="all", target_username="alice") == 2
    # Overflow admin queue (maxsize=2) -> oldest dropped, newest retained cleanly without blocking.
    assert bus.publish("webhook_listen", {"cursor": 1}, audience="admin") == 1
    assert bus.dropped_count == 1

    first = sub_admin.queue.get_nowait()
    second = sub_admin.queue.get_nowait()
    assert first is not None and first.event == "activity"
    assert second is not None and second.event == "webhook_listen"

    member_ev = sub_member.queue.get_nowait()
    assert member_ev is not None and member_ev.event == "activity"

    bus.unsubscribe(sub_admin)
    bus.unsubscribe(sub_member)
    assert bus.subscriber_count == 0


@pytest.mark.asyncio
async def test_event_bus_cross_thread_publish_and_close() -> None:
    bus = EventBus()
    sub = bus.subscribe(StreamScope(role="admin"))

    delivered = await asyncio.to_thread(bus.publish, "queue", {"action": "updated"}, audience="admin")
    assert delivered == 1
    item = await asyncio.wait_for(sub.queue.get(), timeout=1.0)
    assert item is not None
    assert item.event == "queue"
    assert item.data == {"action": "updated"}

    bus.close()
    assert bus.is_closed is True
    assert bus.subscriber_count == 0
    sentinel = await asyncio.wait_for(sub.queue.get(), timeout=1.0)
    assert sentinel is None
    assert bus.publish("activity", {"action": "updated"}) == 0


@pytest.mark.asyncio
async def test_event_bus_scope_isolation_matrix() -> None:
    bus = EventBus()
    admin = bus.subscribe(StreamScope(role="admin"))
    alice = bus.subscribe(StreamScope(role="member", username="alice", privacy_owner_id="owner-a"))
    bob = bus.subscribe(StreamScope(role="member", username="bob", privacy_owner_id="owner-b"))
    public = bus.subscribe(StreamScope(role="public"))

    bus.publish(
        "incognito",
        {"scope": "personal"},
        audience="member",
        target_username="alice",
        target_privacy_owner_id="owner-a",
    )
    assert alice.queue.qsize() == 1
    assert admin.queue.qsize() == 0
    assert bob.queue.qsize() == 0
    assert public.queue.qsize() == 0

    bus.publish("incognito", {"scope": "global"}, audience="authenticated")
    assert admin.queue.qsize() == 1
    assert alice.queue.qsize() == 2
    assert bob.queue.qsize() == 1
    assert public.queue.qsize() == 0

    bus.publish("activity", {"action": "updated"}, audience="all", target_username="bob")
    assert admin.queue.qsize() == 2
    assert bob.queue.qsize() == 2
    assert public.queue.qsize() == 1
    assert alice.queue.qsize() == 2


def test_stream_router_requires_explicit_handler_bindings() -> None:
    with pytest.raises(ValueError, match="Missing stream route handlers: stream_events"):
        create_stream_router({})


def test_application_services_event_bus_defaults_none() -> None:
    assert "event_bus" in ApplicationServices.__dataclass_fields__


@pytest.mark.asyncio
async def test_sse_stream_headers_demo_and_role_scoping(tmp_path) -> None:
    config = owned_config(tmp_path)
    config.WEBHOOK_SECRET = "stream-secret-fixture"
    app = create_production_app(config, version=APP_VERSION)
    runtime = app.state.runtime
    runtime.dashboard_auth_mgr.create_account("alice", "synthetic-password-1")
    runtime.dashboard_auth_mgr.create_account("bob", "synthetic-password-2")
    alice_session = runtime.dashboard_auth_mgr.authenticate("alice", "synthetic-password-1")
    assert alice_session is not None

    async with make_async_test_client(app) as asgi_client:
        # Demo mode returns one finite frame and closes cleanly without subscribing.
        demo_resp = await asgi_client.get("/api/stream?demo=true")
        assert demo_resp.status_code == 200
        assert demo_resp.headers["content-type"].startswith("text/event-stream")
        assert demo_resp.headers["x-accel-buffering"] == "no"
        assert "event: connected" in demo_resp.text
        assert '"demo":true' in demo_resp.text
        assert runtime.event_bus.subscriber_count == 0

    async with _live_server(app) as base_url:
        async with (
            httpx.AsyncClient(base_url=base_url) as public_client,
            httpx.AsyncClient(
                base_url=base_url, cookies={"dashboard_session": alice_session.session_token}
            ) as member_client,
            httpx.AsyncClient(base_url=base_url, headers={"x-webhook-secret": config.WEBHOOK_SECRET}) as admin_client,
        ):
            async with (
                public_client.stream("GET", "/api/stream") as public_stream,
                member_client.stream("GET", "/api/stream") as member_stream,
                admin_client.stream("GET", "/api/stream") as admin_stream,
            ):
                assert public_stream.headers["x-accel-buffering"] == "no"
                assert "no-store" in public_stream.headers["cache-control"]

                pub_lines = public_stream.aiter_lines()
                mem_lines = member_stream.aiter_lines()
                adm_lines = admin_stream.aiter_lines()

                pub_init = await _read_sse_events(pub_lines, count=1)
                mem_init = await _read_sse_events(mem_lines, count=1)
                adm_init = await _read_sse_events(adm_lines, count=1)
                assert pub_init[0] == {"id": None, "event": "connected", "data": {"scope": "public"}}
                assert mem_init[0] == {"id": None, "event": "connected", "data": {"scope": "member"}}
                assert adm_init[0] == {"id": None, "event": "connected", "data": {"scope": "admin"}}
                assert runtime.event_bus.subscriber_count == 3

                # Admin-only queue, listener, and reconciliation events must not leak to public or member.
                runtime.queue_mgr.enqueue(
                    "sync_collection", {"movies": [{"title": "Secret"}]}, error="temporary", username="alice"
                )
                runtime.webhook_debugger.record_listener_attempt("plex", "/webhook", 200, "received")
                runtime.event_bus.publish(
                    "reconciliation",
                    {"mode": "reconcile", "status": "syncing", "in_progress": True, "processed": 1, "total": 4},
                    audience="admin",
                )

                # Another user's activity must go to admin and public (masked poll trigger), not Alice.
                bob_media = ParsedMedia(
                    event="media.scrobble",
                    username="bob",
                    title="Confidential Movie",
                    media_type="movie",
                    progress=95.0,
                    server_type="plex",
                )
                runtime.log_event(bob_media, "scrobble", {"status": "ok", "synced_trackers": ["trakt"]})

                # Global playback trigger for Alice reaches admin, Alice, and public with zero private details.
                alice_media = ParsedMedia(
                    event="media.play",
                    username="alice",
                    title="Private Episode Name",
                    media_type="episode",
                    show_title="Hidden Series",
                    season=1,
                    episode=1,
                    progress=10.0,
                    duration_ms=1_200_000,
                    view_offset_ms=120_000,
                    server_type="plex",
                )
                runtime.playback_mgr.update_playback(alice_media, state="playing")

                adm_events = await _read_sse_events(adm_lines, count=5)
                assert [ev["event"] for ev in adm_events] == [
                    "queue",
                    "webhook_listen",
                    "reconciliation",
                    "activity",
                    "playback",
                ]
                mem_events = await _read_sse_events(mem_lines, count=1)
                assert mem_events[0]["event"] == "playback"
                pub_events = await _read_sse_events(pub_lines, count=2)
                assert [ev["event"] for ev in pub_events] == ["activity", "playback"]
                wire_text = json.dumps(pub_events)
                assert "Confidential Movie" not in wire_text
                assert "Private Episode Name" not in wire_text
                assert "alice" not in wire_text
                assert "bob" not in wire_text
                assert "Secret" not in wire_text
    assert runtime.event_bus.subscriber_count == 0


@pytest.mark.asyncio
async def test_sse_incognito_isolation_and_neutral_skip_broadcast(tmp_path) -> None:
    config = owned_config(tmp_path)
    config.WEBHOOK_SECRET = "incognito-sse-secret"
    app = create_production_app(
        config,
        version=APP_VERSION,
        transport_factory=lambda: httpx.MockTransport(lambda req: httpx.Response(201, json={"action": "start"})),
    )
    runtime = app.state.runtime
    runtime.trakt.save_tokens({"access_token": "fixture-token", "created_at": int(time.time()), "expires_in": 604_800})
    runtime.dashboard_auth_mgr.create_account("viewer", "synthetic-password-9")
    runtime.dashboard_auth_mgr.bind_media_account("viewer", "jellyfin", "srv-1", "jf-user-1")

    async with _live_server(app) as base_url:
        async with (
            httpx.AsyncClient(base_url=base_url) as public_client,
            httpx.AsyncClient(base_url=base_url, headers={"x-webhook-secret": config.WEBHOOK_SECRET}) as admin_client,
        ):
            async with (
                public_client.stream("GET", "/api/stream") as public_stream,
                admin_client.stream("GET", "/api/stream") as admin_stream,
            ):
                pub_lines = public_stream.aiter_lines()
                adm_lines = admin_stream.aiter_lines()
                await _read_sse_events(pub_lines, count=1)
                await _read_sse_events(adm_lines, count=1)

                # Active playback while tracking -> skip-session emits neutral playback refresh
                # without leaking Incognito.
                runtime.settings_mgr.set_server_enabled("jellyfin", True)
                jf_payload = {
                    "NotificationType": "PlaybackStart",
                    "ServerId": "srv-1",
                    "UserId": "jf-user-1",
                    "NotificationUsername": "viewer",
                    "PlaySessionId": "jf-sess-skip",
                    "RunTimeTicks": 36_000_000_000,
                    "PlaybackPositionTicks": 9_000_000_000,
                    "Item": {
                        "Id": "item-skip-1",
                        "Type": "Movie",
                        "Name": "Skippable Movie",
                        "ProductionYear": 2024,
                        "RunTimeTicks": 36_000_000_000,
                    },
                }
                start_resp = await admin_client.post("/webhook/jellyfin", json=jf_payload)
                assert start_resp.status_code == 200
                pub_start = await _read_sse_events(pub_lines, count=2)
                adm_start = await _read_sse_events(adm_lines, count=3)
                assert {ev["event"] for ev in pub_start} == {"playback", "activity"}
                assert {ev["event"] for ev in adm_start} == {"playback", "activity", "webhook_listen"}

                sessions_resp = await admin_client.get("/api/incognito/sessions")
                assert sessions_resp.status_code == 200
                sess_id = sessions_resp.json()["sessions"][0]["session_id"]

                skip_resp = await admin_client.post("/api/incognito/skip-session", json={"session_id": sess_id})
                assert skip_resp.status_code == 200

                pub_skip = await _read_sse_events(pub_lines, count=1)
                assert pub_skip[0]["event"] == "playback"
                assert pub_skip[0]["data"] == {"reason": "updated"}
                assert "incognito" not in json.dumps(pub_skip).lower()
                assert "skip" not in json.dumps(pub_skip).lower()

                adm_skip = await _read_sse_events(adm_lines, count=2)
                assert {ev["event"] for ev in adm_skip} == {"incognito", "playback"}

                # Enable global Incognito pause -> emits incognito change event.
                pause_resp = await admin_client.post("/api/incognito/enable", json={"duration_minutes": 60})
                assert pause_resp.status_code == 200
                incog_frames = await _read_sse_events(adm_lines, count=1)
                assert incog_frames[0]["event"] == "incognito"

                # Attempt playback and webhook ingestion while paused: zero playback/activity/listen events emit.
                hidden_media = ParsedMedia(
                    event="media.play",
                    username="jf-user-1",
                    account_id="jf-user-1",
                    server_id="srv-1",
                    session_id="jf-sess-hidden",
                    title="Secret Incognito Show",
                    media_type="movie",
                    progress=50.0,
                    server_type="jellyfin",
                )
                runtime.playback_mgr.update_playback(hidden_media, state="playing")
                runtime.log_event(hidden_media, "bypassed", {"status": "ignored", "reason": "incognito"})
                capture = runtime.webhook_debugger.record(
                    "jellyfin",
                    "/webhook/jellyfin",
                    {"NotificationType": "PlaybackStart"},
                    {},
                    "ignored",
                    "incognito",
                    media_title="Secret Incognito Show",
                    media=hidden_media,
                )
                runtime.webhook_debugger.record_listener_attempt(
                    "jellyfin", "/webhook/jellyfin", 200, "received", capture_id=capture["id"]
                )

                # Send sentinel events: must arrive immediately with zero hidden events ahead of them.
                runtime.event_bus.publish("queue", {"action": "sentinel"}, audience="admin")
                runtime.event_bus.publish("playback", {"reason": "sentinel"}, audience="all")
                adm_next = await _read_sse_events(adm_lines, count=2)
                assert adm_next[0] == {"id": adm_next[0]["id"], "event": "queue", "data": {"action": "sentinel"}}
                assert adm_next[1] == {"id": adm_next[1]["id"], "event": "playback", "data": {"reason": "sentinel"}}
                pub_next = await _read_sse_events(pub_lines, count=1)
                assert pub_next[0]["data"] == {"reason": "sentinel"}
    assert runtime.event_bus.subscriber_count == 0


@pytest.mark.asyncio
async def test_sse_capacity_limit_returns_503_and_shutdown_closes_streams(tmp_path) -> None:
    config = owned_config(tmp_path)
    app = create_production_app(config, version=APP_VERSION)
    runtime = app.state.runtime
    runtime.event_bus.max_subscribers = 1

    async with _live_server(app) as base_url:
        async with (
            httpx.AsyncClient(base_url=base_url) as client_one,
            httpx.AsyncClient(base_url=base_url) as client_two,
        ):
            async with client_one.stream("GET", "/api/stream") as stream_one:
                lines_one = stream_one.aiter_lines()
                await _read_sse_events(lines_one, count=1)
                over_cap = await client_two.get("/api/stream")
                assert over_cap.status_code == 503
                assert over_cap.headers.get("retry-after") == "10"

                # Closing runtime unblocks open stream cleanly.
                await runtime.aclose()
                remaining = [line async for line in lines_one]
                assert remaining == []
    assert runtime.event_bus.subscriber_count == 0
