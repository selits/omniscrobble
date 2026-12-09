import json
from datetime import datetime, timezone
from unittest.mock import AsyncMock

import httpx
import pytest

from app.plex_parser import ParsedMedia
from app.services.automation_rules import AutomationRuleError, AutomationRulesManager
from app.services.queue_manager import process_queue
from tests.helpers import make_async_test_client


def make_rule(**overrides):
    rule = {
        "name": "Living room films",
        "enabled": True,
        "priority": 100,
        "conditions": {"servers": ["plex"], "media_types": ["movie"]},
        "action": "suppress",
    }
    rule.update(overrides)
    return rule


def test_rule_evaluation_is_ordered_explains_conflicts_and_defaults_to_allow(tmp_path):
    manager = AutomationRulesManager(tmp_path / "rules.json")
    rules = manager.replace_rules(
        [
            make_rule(name="First match", priority=10),
            make_rule(name="Later allow", priority=20, action="allow"),
        ]
    )
    matched = manager.evaluate({"server": "Plex", "media_type": "movie"})
    assert matched["decision"] == "suppress"
    assert matched["matched_rule"]["name"] == "First match"
    assert matched["conflicts"] == [{"id": rules[1]["id"], "name": "Later allow", "action": "allow", "priority": 20}]
    assert "conflicting rule" in matched["reason"]
    assert manager.evaluate({"server": "emby", "media_type": "movie"})["decision"] == "allow"


def test_rule_conditions_support_device_user_library_and_local_time_windows(tmp_path):
    manager = AutomationRulesManager(tmp_path / "rules.json")
    manager.replace_rules(
        [
            make_rule(
                conditions={
                    "servers": ["plex"],
                    "libraries": ["Kids"],
                    "media_types": ["movie"],
                    "devices": ["Living Room"],
                    "users": ["Casey"],
                    "time_window": {"start": "20:00", "end": "01:00", "days": ["mon"], "timezone": "UTC"},
                }
            )
        ]
    )
    event = {"server": "plex", "library": "Kids", "media_type": "movie", "device": "living room", "user": "casey"}
    after_midnight = manager.evaluate(event, now=datetime(2026, 10, 6, 0, 30, tzinfo=timezone.utc))
    assert after_midnight["decision"] == "suppress"
    assert manager.evaluate(event, now=datetime(2026, 10, 6, 2, 0, tzinfo=timezone.utc))["decision"] == "allow"


def test_rules_reject_match_all_invalid_windows_and_incomplete_routes(tmp_path):
    manager = AutomationRulesManager(tmp_path / "rules.json")
    with pytest.raises(AutomationRuleError, match="at least one condition"):
        manager.replace_rules([make_rule(conditions={})])
    with pytest.raises(AutomationRuleError, match="Wildcard-only"):
        manager.replace_rules([make_rule(conditions={"servers": ["*"]})])
    with pytest.raises(AutomationRuleError, match="HH:MM"):
        manager.replace_rules(
            [make_rule(conditions={"time_window": {"start": "late", "end": "01:00", "days": ["mon"]}})]
        )
    with pytest.raises(AutomationRuleError, match="select at least one"):
        manager.replace_rules([make_rule(action="route")])
    with pytest.raises(AutomationRuleError, match="same priority"):
        manager.replace_rules([make_rule(action="allow", priority=4), make_rule(action="suppress", priority=4)])


def test_rules_persist_and_preview_evaluation_does_not_write(tmp_path):
    path = tmp_path / "rules.json"
    manager = AutomationRulesManager(path)
    saved = manager.replace_rules([make_rule()])
    before = path.read_text()
    candidate = AutomationRulesManager.validate_rules([make_rule(action="allow")])
    preview = manager.evaluate_rules({"server": "plex", "media_type": "movie"}, candidate)
    assert preview["decision"] == "allow"
    assert path.read_text() == before
    assert AutomationRulesManager(path).list_rules() == saved


@pytest.mark.asyncio
async def test_live_suppress_rule_holds_event_before_tracker_dispatch(tmp_path, monkeypatch, runtime):

    manager = AutomationRulesManager(tmp_path / "rules.json")
    manager.replace_rules([make_rule()])
    monkeypatch.setattr(runtime, "automation_rules_mgr", manager)
    old_events = list(runtime.recent_events)
    runtime.recent_events.clear()
    try:
        media = runtime.ParsedMedia(
            event="media.play",
            username="casey",
            media_type="movie",
            title="A sample film",
            server_type="plex",
            duration_ms=7_200_000,
        )
        result = await runtime.process_media_event(media)
        assert result["status"] == "ignored"
        assert result["rule"]["name"] == "Living room films"
        assert runtime.recent_events[0]["rule_evaluation"]["decision"] == "suppress"
    finally:
        runtime.recent_events.clear()
        runtime.recent_events.extend(old_events)


@pytest.mark.asyncio
async def test_live_route_rule_uses_selected_trackers_and_records_precedence(tmp_path, monkeypatch, runtime):
    from unittest.mock import AsyncMock

    manager = AutomationRulesManager(tmp_path / "route-rules.json")
    manager.replace_rules(
        [
            make_rule(
                action="route",
                trackers=["trakt"],
                conditions={"servers": ["plex"], "media_types": ["movie"]},
            )
        ]
    )
    monkeypatch.setattr(runtime, "automation_rules_mgr", manager)
    monkeypatch.setattr(
        runtime.multi_tracker,
        "dispatch_scrobble",
        AsyncMock(
            return_value={
                "status": "success",
                "trackers": ["trakt"],
                "trakt": {"status": "success"},
                "skipped": {},
            }
        ),
    )
    monkeypatch.setattr(runtime.playback_mgr, "update_playback", lambda *_args, **_kwargs: None)
    old_events = list(runtime.recent_events)
    runtime.recent_events.clear()
    try:
        media = runtime.ParsedMedia(
            event="media.play",
            username="casey",
            media_type="movie",
            title="Route film",
            server_type="plex",
            duration_ms=7_200_000,
        )
        result = await runtime.process_media_event(media)
        assert result["status"] == "success"
        assert result["rule"]["name"] == "Living room films"
        runtime.multi_tracker.dispatch_scrobble.assert_awaited_once()
        assert runtime.multi_tracker.dispatch_scrobble.await_args.kwargs["selected_trackers"] == ["trakt"]
        event = runtime.recent_events[0]
        assert event["rule_evaluation"]["decision"] == "route"
        assert event["tracker_delivery"]["trakt"] == "success"
    finally:
        runtime.recent_events.clear()
        runtime.recent_events.extend(old_events)


@pytest.mark.asyncio
async def test_automation_rule_admin_api_supports_evaluate_and_non_mutating_preview(tmp_path, monkeypatch, runtime):
    import httpx

    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "automation-test-secret")
    monkeypatch.setattr(runtime, "automation_rules_mgr", AutomationRulesManager(tmp_path / "api-rules.json"))
    transport = httpx.ASGITransport(app=runtime.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        denied = await client.get("/api/automation/rules")
        assert denied.status_code == 401
        headers = {"x-webhook-secret": "automation-test-secret"}
        saved = await client.put("/api/automation/rules", headers=headers, json=[make_rule()])
        assert saved.status_code == 200
        payload = {"event": {"server": "plex", "media_type": "movie"}}
        evaluated = await client.post("/api/automation/rules/evaluate", headers=headers, json=payload)
        assert evaluated.json()["decision"] == "suppress"
        before = await client.get("/api/automation/rules", headers=headers)
        preview = await client.post(
            "/api/automation/rules/preview",
            headers=headers,
            json={
                "rules": [make_rule(action="allow")],
                "event": payload["event"],
            },
        )
        assert preview.status_code == 200
        assert preview.json()["current"]["decision"] == "suppress"
        assert preview.json()["proposed"]["decision"] == "allow"
        assert preview.json()["decision_changes"] is True
        assert preview.json()["writes_applied"] is False
        after = await client.get("/api/automation/rules", headers=headers)
        assert after.json() == before.json()


@pytest.mark.asyncio
async def test_review_queue_rejects_or_approves_held_events_without_raw_payload(tmp_path, monkeypatch, runtime):
    from unittest.mock import AsyncMock

    import httpx

    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "review-test-secret")
    manager = AutomationRulesManager(tmp_path / "review-rules.json")
    manager.replace_rules([make_rule(action="review")])
    monkeypatch.setattr(runtime, "automation_rules_mgr", manager)
    original_events = list(runtime.recent_events)
    runtime.recent_events.clear()
    transport = httpx.ASGITransport(app=runtime.app)
    try:
        first = runtime.ParsedMedia(
            event="media.play",
            username="casey",
            media_type="movie",
            title="Reject film",
            server_type="plex",
            duration_ms=7_200_000,
            file_path="/private/library/file.mkv",
            raw_payload={"token": "never-store"},
        )
        held = await runtime.process_media_event(first)
        event_id = held["event_id"]
        stored = runtime.recent_events[0]
        assert stored["review_status"] == "pending"
        assert "file_path" not in stored["review_payload"]
        assert "raw_payload" not in stored["review_payload"]

        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            assert (await client.get("/api/automation/review")).status_code == 401
            headers = {"x-webhook-secret": "review-test-secret"}
            queue = await client.get("/api/automation/review", headers=headers)
            assert queue.json()["total"] == 1
            assert "review_payload" not in queue.json()["pending"][0]
            rejected = await client.post(
                f"/api/automation/review/{event_id}", headers=headers, json={"decision": "reject"}
            )
            assert rejected.status_code == 200
            assert runtime.recent_events[0]["review_status"] == "rejected"

            second = runtime.ParsedMedia(
                event="media.play",
                username="casey",
                media_type="movie",
                title="Approve film",
                server_type="plex",
                duration_ms=7_200_000,
            )
            approved_event = await runtime.process_media_event(second)
            replay = AsyncMock(return_value={"status": "success", "event_id": "approved-playback-event"})
            monkeypatch.setattr(runtime, "process_media_event", replay)
            approved = await client.post(
                f"/api/automation/review/{approved_event['event_id']}", headers=headers, json={"decision": "approve"}
            )
            assert approved.status_code == 200
            replay.assert_awaited_once()
            assert replay.await_args.kwargs["skip_automation_rules"] is True
            assert (
                next(event for event in runtime.recent_events if event["event_id"] == approved_event["event_id"])[
                    "review_status"
                ]
                == "approved"
            )
    finally:
        runtime.recent_events.clear()
        runtime.recent_events.extend(original_events)


@pytest.mark.asyncio
async def test_review_rechecks_original_path_and_preserves_session_for_retry(runtime, tmp_path, monkeypatch):
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "review-fixture-secret")
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.trakt, "scrobble_stop", AsyncMock(return_value={"action": "scrobble"}))
    monkeypatch.setattr(runtime, "execute_multi_tracker_dispatch", AsyncMock())
    history = AsyncMock(return_value={"status": 429, "error": "rate limited"})
    monkeypatch.setattr(runtime.trakt, "sync_history", history)
    rules = AutomationRulesManager(tmp_path / "review.json")
    rules.replace_rules([make_rule(action="review", conditions={"servers": ["jellyfin"]})])
    monkeypatch.setattr(runtime, "automation_rules_mgr", rules)
    private_path = "/media/restricted/evidence.mkv"
    media = ParsedMedia(
        event="media.scrobble",
        username="viewer",
        media_type="movie",
        title="Held film",
        server_type="jellyfin",
        duration_ms=7_200_000,
        progress=95,
        raw_payload={
            "ServerId": "fixture-server",
            "UserId": "fixture-account",
            "PlaySessionId": "fixture-session",
            "Item": {"Path": private_path},
            "private_extra": "omitted-raw-value",
        },
    )
    held = await runtime.process_media_event(media, endpoint_name="webhook_jellyfin")
    assert held["status"] == "pending_review"
    event_id = held["event_id"]
    disk = json.loads(runtime.EVENTS_FILE.read_text())
    evidence = disk[0]["review_evidence"]
    assert evidence["file_path"] == private_path
    assert evidence["session_id"] == "fixture-session"
    assert "omitted-raw-value" not in json.dumps(disk)
    runtime.reload_recent_events_in_place()
    runtime.settings_mgr.update_rules_settings({"ignore_path_patterns": ["restricted"]})
    headers = {"x-webhook-secret": "review-fixture-secret"}
    approval = f"/api/automation/review/{event_id}"

    async with make_async_test_client(runtime.app) as client:
        for path in ("/api/events", "/api/automation/review"):
            response = await client.get(path, headers=headers)
            assert response.status_code == 200
            assert all(value not in response.text for value in (private_path, "fixture-session", "review_evidence"))
        denied = await client.post(approval, headers=headers, json={"decision": "approve"})
        assert denied.status_code == 409
        assert private_path not in denied.text and "restricted" not in denied.text
        assert runtime.recent_events[0]["review_status"] == "pending"
        history.assert_not_awaited()

        runtime.settings_mgr.update_rules_settings({"ignore_path_patterns": []})
        approved = await client.post(approval, headers=headers, json={"decision": "approve"})
    assert approved.status_code == 200 and approved.json()["status"] == "approved"
    history.assert_awaited_once()
    held_record = next(row for row in runtime.recent_events if row["event_id"] == event_id)
    assert "review_evidence" not in held_record
    rows = runtime.queue_mgr.get_pending()
    assert len(rows) == 1
    operation = runtime.queue_mgr.get_operation(rows[0]["id"])
    assert operation.context.playback.scoped_key == ("jellyfin", "fixture-server", "fixture-account", "fixture-session")
    assert operation.context.timing.occurred_at is None
    assert operation.to_payload() == history.await_args.args[0]


@pytest.mark.parametrize("change", ["before-approval", "before-post", "before-queue-replay"])
@pytest.mark.asyncio
async def test_legacy_review_holds_when_current_rules_need_missing_path(runtime, monkeypatch, change):
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "review-fixture-secret")
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: True)
    monkeypatch.setattr(runtime.trakt, "scrobble_stop", AsyncMock(return_value={"action": "scrobble"}))
    monkeypatch.setattr(runtime, "execute_multi_tracker_dispatch", AsyncMock())
    media = ParsedMedia(
        event="media.scrobble",
        username="viewer",
        media_type="movie",
        title="Legacy held film",
        duration_ms=7_200_000,
        progress=95,
    )
    event_id = runtime.log_event(
        media, "pending_review", {"status": "pending_review"}, review_payload=media.model_dump()
    )
    requests = []

    async def auth_token():
        if change == "before-post":
            runtime.settings_mgr.update_rules_settings({"ignore_path_patterns": ["restricted"]})
        return "fixture-access"

    def respond(request):
        requests.append(request)
        return httpx.Response(429)

    monkeypatch.setattr(runtime.trakt, "get_valid_token", auth_token)
    monkeypatch.setattr(runtime.trakt, "_sleep", AsyncMock())
    if change == "before-approval":
        runtime.settings_mgr.update_rules_settings({"ignore_path_patterns": ["restricted"]})
    headers = {"x-webhook-secret": "review-fixture-secret"}
    async with (
        make_async_test_client(runtime.app) as client,
        httpx.AsyncClient(transport=httpx.MockTransport(respond)) as provider,
    ):
        monkeypatch.setattr(runtime.trakt, "get_client", lambda: provider)
        response = await client.post(
            f"/api/automation/review/{event_id}", headers=headers, json={"decision": "approve"}
        )
        if change == "before-approval":
            assert response.status_code == 409
            assert runtime.recent_events[0]["review_status"] == "pending"
        elif change == "before-post":
            assert response.status_code == 200
            assert response.json()["result"]["result"]["history"]["status"] == "skipped"
        else:
            assert response.status_code == 200
            requests.clear()
            runtime.settings_mgr.update_rules_settings({"ignore_path_patterns": ["restricted"]})
            drained = await process_queue(
                runtime.trakt, runtime.queue_mgr, eligibility_policy=runtime.multi_tracker.eligibility
            )
            assert drained == {"processed": 0, "succeeded": 0, "failed": 0}
            assert len(runtime.queue_mgr.get_pending()) == 1
    assert requests == []


@pytest.mark.asyncio
async def test_concurrent_review_approvals_dispatch_only_once(tmp_path, monkeypatch, runtime):
    """A pending review is claimed before approval dispatch yields to another request."""
    import asyncio

    import httpx

    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "review-race-secret")
    manager = AutomationRulesManager(tmp_path / "review-race-rules.json")
    manager.replace_rules([make_rule(action="review")])
    monkeypatch.setattr(runtime, "automation_rules_mgr", manager)
    original_events = list(runtime.recent_events)
    runtime.recent_events.clear()
    media = runtime.ParsedMedia(
        event="media.play",
        username="casey",
        media_type="movie",
        title="Single approval",
        server_type="plex",
        duration_ms=7_200_000,
    )
    held = await runtime.process_media_event(media)
    dispatched = asyncio.Event()
    dispatch_count = 0

    async def slow_dispatch(*_args, **_kwargs):
        nonlocal dispatch_count
        dispatch_count += 1
        await asyncio.sleep(0.05)
        dispatched.set()
        return {"status": "success", "event_id": "one-replay"}

    monkeypatch.setattr(runtime, "process_media_event", slow_dispatch)
    transport = httpx.ASGITransport(app=runtime.app)
    headers = {"x-webhook-secret": "review-race-secret"}
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            first, second = await asyncio.gather(
                client.post(
                    f"/api/automation/review/{held['event_id']}", headers=headers, json={"decision": "approve"}
                ),
                client.post(
                    f"/api/automation/review/{held['event_id']}", headers=headers, json={"decision": "approve"}
                ),
            )
        assert dispatched.is_set()
        assert sorted([first.status_code, second.status_code]) == [200, 404]
        assert dispatch_count == 1
    finally:
        runtime.recent_events.clear()
        runtime.recent_events.extend(original_events)
