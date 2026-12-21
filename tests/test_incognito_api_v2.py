"""API, auth, CSRF, IDOR, and demo-isolation tests for Incognito Mode V2 endpoints."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock

import pytest

from tests.helpers import make_async_test_client

if TYPE_CHECKING:
    from app.runtime import ProductionRuntime


def _bind_member_media(runtime: ProductionRuntime, username: str, server_id: str, account_id: str) -> None:
    runtime.dashboard_auth_mgr.bind_media_account(username, "jellyfin", server_id, account_id)


def _clear_member_bindings(runtime: ProductionRuntime, username: str) -> None:
    runtime.dashboard_auth_mgr.unbind_media_account(username, "jellyfin")


def _create_member_session(runtime: ProductionRuntime, username: str) -> tuple[str, str]:
    auth = runtime.dashboard_auth_mgr
    auth.create_account(username, "synthetic-password")
    session = auth.authenticate(username, "synthetic-password")
    assert session is not None
    return session.session_token, session.csrf_token


def _read_audit_text(runtime: ProductionRuntime) -> str:
    audit_path = runtime.dashboard_auth_mgr.accounts_file.with_name("dashboard_accounts_audit.json")
    return audit_path.read_text(encoding="utf-8") if audit_path.exists() else ""


@pytest.mark.asyncio
async def test_global_exclusions_crud_validation_and_audit_redaction(
    runtime: ProductionRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "fixture-v2-admin-secret")
    headers = {"x-webhook-secret": "fixture-v2-admin-secret"}

    async with make_async_test_client(runtime.app) as client:
        # Unauthenticated and ?demo=true without auth are rejected.
        assert (await client.get("/api/incognito/exclusions")).status_code == 401
        assert (await client.get("/api/incognito/exclusions?demo=true")).status_code == 401

        # Reject extra fields, invalid provider, missing episode coords, and movie coords.
        assert (
            await client.post(
                "/api/incognito/exclusions",
                json={"media_kind": "movie", "canonical_ids": {"tmdb": "27205"}, "unexpected": True},
                headers=headers,
            )
        ).status_code == 422
        assert (
            await client.post(
                "/api/incognito/exclusions",
                json={"media_kind": "movie", "canonical_ids": {"trakt": "999"}},
                headers=headers,
            )
        ).status_code == 422
        assert (
            await client.post(
                "/api/incognito/exclusions",
                json={"media_kind": "episode", "canonical_ids": {"tmdb": "1396"}, "season": 1},
                headers=headers,
            )
        ).status_code == 422
        assert (
            await client.post(
                "/api/incognito/exclusions",
                json={"media_kind": "movie", "canonical_ids": {"tmdb": "27205"}, "season": 1},
                headers=headers,
            )
        ).status_code == 422

        created = await client.post(
            "/api/incognito/exclusions",
            json={
                "media_kind": "series",
                "canonical_ids": {"tmdb": 1396, "imdb": "tt0903747"},
                "label": "Secret Private Show",
            },
            headers=headers,
        )
        assert created.status_code == 200
        rule = created.json()["rule"]
        assert rule["scope"] == "global"
        assert rule["media_kind"] == "series"
        assert rule["canonical_ids"] == {"imdb": "tt0903747", "tmdb": "1396"}
        assert rule["active"] is True
        rule_id = rule["rule_id"]

        listed = await client.get("/api/incognito/exclusions", headers=headers)
        assert listed.status_code == 200
        assert [r["rule_id"] for r in listed.json()["rules"]] == [rule_id]

        # Deactivate hides from default list but shows with include_inactive=true.
        patched = await client.patch(
            f"/api/incognito/exclusions/{rule_id}",
            json={"active": False},
            headers=headers,
        )
        assert patched.status_code == 200
        assert patched.json()["rule"]["active"] is False
        assert (await client.get("/api/incognito/exclusions", headers=headers)).json()["rules"] == []
        with_inactive = await client.get("/api/incognito/exclusions?include_inactive=true", headers=headers)
        assert [r["rule_id"] for r in with_inactive.json()["rules"]] == [rule_id]

        # Delete removes rule record without touching session_decisions.
        with runtime.incognito_mgr.store.transaction() as conn:
            conn.execute(
                """INSERT INTO session_decisions (
                       decision_id, identity_key, owner_id, source_service, server_instance_id,
                       upstream_account_id, playback_session_id, player_id, native_item_id,
                       upstream_event_id, identity_confidence, media_type, canonical_ids,
                       season_number, episode_number, started_at, ended_at, decision,
                       reason_code, source_event_ids, created_at, updated_at
                   ) VALUES (
                       'dec-keep', 'key-keep', NULL, 'plex', 'srv-1', 'u1', NULL, 'p1', 'n1',
                       NULL, 'possible', 'series', '{"tmdb":"1396"}', NULL, NULL, 100.0, NULL,
                       'private', 'exclusion_rule_match', '[]', 100.0, 100.0
                   )"""
            )
        deleted = await client.delete(f"/api/incognito/exclusions/{rule_id}", headers=headers)
        assert deleted.status_code == 200
        assert deleted.json() == {"deleted": True, "rule_id": rule_id}
        assert (await client.delete(f"/api/incognito/exclusions/{rule_id}", headers=headers)).status_code == 404
        with runtime.incognito_mgr.store.read_transaction() as conn:
            kept = conn.execute("SELECT decision FROM session_decisions WHERE decision_id='dec-keep'").fetchone()
            assert kept is not None and kept["decision"] == "private"

    audit_text = _read_audit_text(runtime)
    assert "incognito_rule_created" in audit_text
    assert "incognito_rule_deactivated" in audit_text
    assert "incognito_rule_deleted" in audit_text
    assert "Secret Private Show" not in audit_text
    assert "tt0903747" not in audit_text
    assert "1396" not in audit_text


@pytest.mark.asyncio
async def test_global_schedules_crud_validation_and_audit_redaction(
    runtime: ProductionRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "fixture-v2-admin-secret")
    headers = {"x-webhook-secret": "fixture-v2-admin-secret"}

    async with make_async_test_client(runtime.app) as client:
        assert (await client.get("/api/incognito/schedules")).status_code == 401
        assert (await client.get("/api/incognito/schedules?demo=true")).status_code == 401

        # Reject invalid timezone, equal start/end, and bool ints.
        assert (
            await client.post(
                "/api/incognito/schedules",
                json={
                    "name": "Bad TZ",
                    "days_mask": 127,
                    "start_minute": 60,
                    "end_minute": 120,
                    "timezone": "Mars/Olympus",
                },
                headers=headers,
            )
        ).status_code == 422
        assert (
            await client.post(
                "/api/incognito/schedules",
                json={
                    "name": "Zero Len",
                    "days_mask": 127,
                    "start_minute": 60,
                    "end_minute": 60,
                    "timezone": "UTC",
                },
                headers=headers,
            )
        ).status_code == 422
        assert (
            await client.post(
                "/api/incognito/schedules",
                json={
                    "name": "Bool Days",
                    "days_mask": True,
                    "start_minute": 60,
                    "end_minute": 120,
                    "timezone": "UTC",
                },
                headers=headers,
            )
        ).status_code == 422

        created = await client.post(
            "/api/incognito/schedules",
            json={
                "name": "Late Secret Window",
                "days_mask": 31,
                "start_minute": 22 * 60,
                "end_minute": 2 * 60,
                "timezone": "America/New_York",
            },
            headers=headers,
        )
        assert created.status_code == 200
        sched = created.json()["schedule"]
        sched_id = sched["schedule_id"]
        assert sched["scope"] == "global"
        assert sched["active"] is True

        # Empty PATCH rejected; updating start_minute to equal existing end_minute returns 422.
        assert (await client.patch(f"/api/incognito/schedules/{sched_id}", json={}, headers=headers)).status_code == 422
        assert (
            await client.patch(
                f"/api/incognito/schedules/{sched_id}",
                json={"start_minute": 2 * 60},
                headers=headers,
            )
        ).status_code == 422

        updated = await client.patch(
            f"/api/incognito/schedules/{sched_id}",
            json={"active": False},
            headers=headers,
        )
        assert updated.status_code == 200
        assert updated.json()["schedule"]["active"] is False

        listed = await client.get("/api/incognito/schedules", headers=headers)
        assert [s["schedule_id"] for s in listed.json()["schedules"]] == [sched_id]

        deleted = await client.delete(f"/api/incognito/schedules/{sched_id}", headers=headers)
        assert deleted.status_code == 200
        assert deleted.json() == {"deleted": True, "schedule_id": sched_id}

    audit_text = _read_audit_text(runtime)
    assert "incognito_schedule_created" in audit_text
    assert "incognito_schedule_updated" in audit_text
    assert "incognito_schedule_deleted" in audit_text
    assert "Late Secret Window" not in audit_text


@pytest.mark.asyncio
async def test_personal_rules_and_schedules_csrf_binding_and_idor_isolation(
    runtime: ProductionRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "fixture-v2-admin-secret")
    admin_headers = {"x-webhook-secret": "fixture-v2-admin-secret"}
    alice_token, alice_csrf = _create_member_session(runtime, "alice")
    bob_token, bob_csrf = _create_member_session(runtime, "bob")

    async with make_async_test_client(runtime.app) as client:
        # Create a global rule and schedule so we can verify member isolation against global scope.
        g_rule = (
            await client.post(
                "/api/incognito/exclusions",
                json={"media_kind": "movie", "canonical_ids": {"tmdb": "100"}, "label": "Global Movie"},
                headers=admin_headers,
            )
        ).json()["rule"]["rule_id"]
        g_sched = (
            await client.post(
                "/api/incognito/schedules",
                json={
                    "name": "Global Night",
                    "days_mask": 127,
                    "start_minute": 1320,
                    "end_minute": 120,
                    "timezone": "UTC",
                },
                headers=admin_headers,
            )
        ).json()["schedule"]["schedule_id"]

        # Alice without binding cannot create rules or schedules (409), and missing CSRF returns 403.
        client.cookies.set("dashboard_session", alice_token)
        client.cookies.set("csrf_token", alice_csrf)
        assert (await client.get("/api/incognito/exclusions")).status_code == 401
        assert (await client.get("/api/incognito/schedules")).status_code == 401
        assert (
            await client.post(
                "/api/incognito/personal/exclusions",
                json={"media_kind": "movie", "canonical_ids": {"tmdb": "27205"}},
            )
        ).status_code == 403
        alice_headers = {"x-csrf-token": alice_csrf}
        assert (
            await client.post(
                "/api/incognito/personal/exclusions",
                json={"media_kind": "movie", "canonical_ids": {"tmdb": "27205"}},
                headers=alice_headers,
            )
        ).status_code == 409
        assert (
            await client.post(
                "/api/incognito/personal/schedules",
                json={"name": "Night", "days_mask": 127, "start_minute": 1320, "end_minute": 120, "timezone": "UTC"},
                headers=alice_headers,
            )
        ).status_code == 409

        # Bind Alice and Bob media identities; create personal rules and schedules.
        _bind_member_media(runtime, "alice", "srv-1", "alice-jf")
        _bind_member_media(runtime, "bob", "srv-1", "bob-jf")

        a_rule = (
            await client.post(
                "/api/incognito/personal/exclusions",
                json={"media_kind": "movie", "canonical_ids": {"tmdb": "27205"}, "label": "Alice Only"},
                headers=alice_headers,
            )
        ).json()["rule"]["rule_id"]
        a_sched = (
            await client.post(
                "/api/incognito/personal/schedules",
                json={
                    "name": "Alice Window",
                    "days_mask": 127,
                    "start_minute": 1320,
                    "end_minute": 120,
                    "timezone": "UTC",
                },
                headers=alice_headers,
            )
        ).json()["schedule"]["schedule_id"]

        # Alice cannot touch global rules/schedules via personal routes.
        assert (
            await client.patch(
                f"/api/incognito/personal/exclusions/{g_rule}", json={"active": False}, headers=alice_headers
            )
        ).status_code == 404
        assert (
            await client.delete(f"/api/incognito/personal/schedules/{g_sched}", headers=alice_headers)
        ).status_code == 404

        # Admin cannot touch personal rules/schedules via global routes.
        assert (
            await client.patch(f"/api/incognito/exclusions/{a_rule}", json={"active": False}, headers=admin_headers)
        ).status_code == 404
        assert (await client.delete(f"/api/incognito/schedules/{a_sched}", headers=admin_headers)).status_code == 404

        # Bob cannot list, modify, or delete Alice's personal rules/schedules (IDOR isolation).
        client.cookies.set("dashboard_session", bob_token)
        client.cookies.set("csrf_token", bob_csrf)
        bob_headers = {"x-csrf-token": bob_csrf}
        assert (await client.get("/api/incognito/personal/exclusions")).json()["rules"] == []
        assert (await client.get("/api/incognito/personal/schedules")).json()["schedules"] == []
        assert (
            await client.patch(
                f"/api/incognito/personal/exclusions/{a_rule}", json={"active": False}, headers=bob_headers
            )
        ).status_code == 404
        assert (
            await client.delete(f"/api/incognito/personal/exclusions/{a_rule}", headers=bob_headers)
        ).status_code == 404
        assert (
            await client.patch(
                f"/api/incognito/personal/schedules/{a_sched}", json={"active": False}, headers=bob_headers
            )
        ).status_code == 404
        assert (
            await client.delete(f"/api/incognito/personal/schedules/{a_sched}", headers=bob_headers)
        ).status_code == 404

        # After Alice unlinks her last binding, she can disable/delete but cannot re-enable.
        _clear_member_bindings(runtime, "alice")
        client.cookies.set("dashboard_session", alice_token)
        client.cookies.set("csrf_token", alice_csrf)
        assert (
            await client.patch(
                f"/api/incognito/personal/exclusions/{a_rule}", json={"active": False}, headers=alice_headers
            )
        ).status_code == 200
        assert (
            await client.patch(
                f"/api/incognito/personal/exclusions/{a_rule}", json={"active": True}, headers=alice_headers
            )
        ).status_code == 409
        assert (
            await client.patch(
                f"/api/incognito/personal/schedules/{a_sched}", json={"active": False}, headers=alice_headers
            )
        ).status_code == 200
        assert (
            await client.patch(
                f"/api/incognito/personal/schedules/{a_sched}", json={"active": True}, headers=alice_headers
            )
        ).status_code == 409
        assert (
            await client.delete(f"/api/incognito/personal/exclusions/{a_rule}", headers=alice_headers)
        ).status_code == 200
        assert (
            await client.delete(f"/api/incognito/personal/schedules/{a_sched}", headers=alice_headers)
        ).status_code == 200


@pytest.mark.asyncio
async def test_media_search_auth_normalization_dedupe_and_no_audit_leak(
    runtime: ProductionRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "fixture-v2-admin-secret")
    admin_headers = {"x-webhook-secret": "fixture-v2-admin-secret"}
    member_token, member_csrf = _create_member_session(runtime, "viewer")

    monkeypatch.setattr(
        runtime.trakt,
        "search_media",
        AsyncMock(
            return_value=[
                {
                    "type": "movie",
                    "movie": {
                        "title": "Inception",
                        "year": 2010,
                        "ids": {"trakt": 16662, "tmdb": 27205, "imdb": "tt1375666"},
                    },
                },
                {
                    "type": "movie",
                    "movie": {
                        "title": "Inception Duplicate",
                        "year": 2010,
                        "ids": {"tmdb": 27205},
                    },
                },
                {
                    "type": "show",
                    "show": {
                        "title": "No Canonical IDs",
                        "year": 2020,
                        "ids": {"trakt": 99999},
                    },
                },
            ]
        ),
    )
    monkeypatch.setattr(
        runtime.anilist,
        "search_anime",
        AsyncMock(
            return_value={
                "id": 1535,
                "idMal": 1535,
                "title_preferred": "Death Note",
                "format": "TV",
                "year": 2006,
            }
        ),
    )

    async with make_async_test_client(runtime.app) as client:
        assert (await client.get("/api/incognito/media-search?query=inception")).status_code == 401
        assert (await client.get("/api/incognito/media-search?query=inception&demo=true")).status_code == 401
        assert (
            await client.get("/api/incognito/media-search?query=inception&type=invalid", headers=admin_headers)
        ).status_code == 422
        assert (
            await client.get(f"/api/incognito/media-search?query={'a' * 201}", headers=admin_headers)
        ).status_code == 422

        admin_res = await client.get("/api/incognito/media-search?query=inception", headers=admin_headers)
        assert admin_res.status_code == 200
        results = admin_res.json()["results"]
        assert len(results) == 2
        assert results[0] == {
            "media_kind": "movie",
            "title": "Inception",
            "year": 2010,
            "canonical_ids": {"imdb": "tt1375666", "tmdb": "27205"},
            "source": "trakt",
        }
        assert results[1] == {
            "media_kind": "series",
            "title": "Death Note",
            "year": 2006,
            "canonical_ids": {"anilist": "1535", "mal": "1535"},
            "source": "anilist",
        }

        client.cookies.set("dashboard_session", member_token)
        client.cookies.set("csrf_token", member_csrf)
        member_res = await client.get("/api/incognito/media-search?query=death+note&type=anime")
        assert member_res.status_code == 200
        assert len(member_res.json()["results"]) == 1
        assert member_res.json()["results"][0]["source"] == "anilist"

    audit_text = _read_audit_text(runtime)
    assert "inception" not in audit_text.lower()
    assert "death note" not in audit_text.lower()
    assert json.loads(json.dumps(audit_text)) == audit_text
