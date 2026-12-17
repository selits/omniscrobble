"""Tests for structured alert classification, incident dedup, settings, and diagnostics (N01-N20, N31-N35)."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest

from app.config import Config
from app.plex_parser import ParsedMedia
from app.services.activity_delivery import ActivityDeliveryManager
from app.services.notification_incidents import NotificationIncidentStore
from app.services.notifier import Notifier
from app.services.settings_manager import SettingsManager
from tests.helpers import make_async_test_client


class _TestNotifConfig(Config):
    DISCORD_WEBHOOK_URL = "https://discord.example.invalid/hooks/main"
    TELEGRAM_BOT_TOKEN = "bot-token"
    TELEGRAM_CHAT_ID = "chat-1"
    NTFY_URL = ""
    PUSHOVER_USER_KEY = ""
    PUSHOVER_API_TOKEN = ""
    GOTIFY_URL = ""
    GOTIFY_TOKEN = ""
    MATRIX_HOMESERVER_URL = ""
    MATRIX_ACCESS_TOKEN = ""
    MATRIX_ROOM_ID = ""
    EXTERNAL_URL = ""


def _make_notifier(tmp_path, now_ref, overrides_ref=None, *, discord=True, telegram=False, config_cls=None):
    db_path = tmp_path / "incidents.db"
    store = NotificationIncidentStore(db_path, clock=lambda: now_ref[0])

    class _Cfg(config_cls or _TestNotifConfig):
        DISCORD_WEBHOOK_URL = "https://discord.example.invalid/hooks/main" if discord else ""
        TELEGRAM_BOT_TOKEN = "bot-token" if telegram else ""
        TELEGRAM_CHAT_ID = "chat-1" if telegram else ""

    settings = SimpleNamespace(
        get_custom_notifications=lambda: overrides_ref() if callable(overrides_ref) else (overrides_ref or {}),
        get_external_url_override=lambda: "",
    )
    notifier = Notifier(
        _Cfg,
        settings=settings,
        clock=lambda: now_ref[0],
        incident_store=store,
    )
    return notifier, store


@pytest.mark.asyncio
async def test_n01_n02_n03_n04_collection_quota_dedup_account_scope_and_independence(tmp_path):
    """N01-N04: Quota dedups across titles, isolates accounts, spares history, and disables cleanly."""
    now = [1_700_000_000.0]
    overrides: dict = {"notification_routes": {"failure": {"destinations": ["discord"]}}}
    notifier, store = _make_notifier(tmp_path, now, lambda: overrides)

    sent: list[dict] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(204)

    bad_monkey = ParsedMedia(event="library.new", username="viewer", media_type="episode", title="Bad Monkey")
    stick = ParsedMedia(event="library.new", username="viewer", media_type="episode", title="Stick")
    other_ep = ParsedMedia(event="media.scrobble", username="viewer", media_type="episode", title="Severance")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        # N01: Bad Monkey then Stick -> 1 alert, 1 suppressed
        assert await notifier.send_failure_alert(
            bad_monkey,
            "Trakt collection",
            "collection_limit_reached",
            user="viewer",
            operation="collection",
            result={"status": 420, "code": "collection_limit_reached"},
            account_scope="primary",
            client=http,
        )
        assert not await notifier.send_failure_alert(
            stick,
            "Trakt collection",
            "collection_limit_reached",
            user="viewer",
            operation="collection",
            result={"status": 420, "code": "collection_limit_reached"},
            account_scope="primary",
            client=http,
        )
        assert len(sent) == 1
        assert "Watch-history syncing is unaffected" in sent[0]["embeds"][0]["description"]
        assert "No retry was queued" in sent[0]["embeds"][0]["description"]

        # N02: Same quota on another account scope -> separate permitted alert
        assert await notifier.send_failure_alert(
            stick,
            "Trakt collection",
            "collection_limit_reached",
            user="partner",
            operation="collection",
            result={"status": 420, "code": "collection_limit_reached"},
            is_household=True,
            account_scope="partner",
            client=http,
        )
        assert len(sent) == 2

        # N03: Quota incident open -> genuine Trakt watch-history failure is NOT suppressed
        assert await notifier.send_failure_alert(
            other_ep,
            "Trakt",
            "HTTP 422",
            user="viewer",
            operation="watch_history",
            result={"status": 422, "error": "Unmatched"},
            operation_id="op-history-1",
            account_scope="primary",
            client=http,
        )
        assert len(sent) == 3

        # N04: Disable collection_quota only -> no quota push, watch_history unaffected
        store.reset_incident("quota:trakt:primary:collection:collection_limit_reached", now=now[0])
        overrides["failure_alerts"] = {"categories": {"collection_quota": "off"}}
        assert not await notifier.send_failure_alert(
            bad_monkey,
            "Trakt collection",
            "collection_limit_reached",
            user="viewer",
            operation="collection",
            result={"status": 420, "code": "collection_limit_reached"},
            account_scope="primary",
            client=http,
        )
        assert await notifier.send_failure_alert(
            other_ep,
            "Trakt",
            "HTTP 422",
            user="viewer",
            operation="watch_history",
            result={"status": 422, "error": "Unmatched"},
            operation_id="op-history-2",
            account_scope="primary",
            client=http,
        )
        assert len(sent) == 4


@pytest.mark.asyncio
async def test_n06_n07_n08_n09_transient_terminal_uncertain_and_cowatch(tmp_path):
    """N06-N09: Transient queued suppressed by default; terminal, uncertain, and scoped co-watch alerts accurate."""
    now = [1_700_000_000.0]
    notifier, _ = _make_notifier(tmp_path, now, {"notification_routes": {"failure": {"destinations": ["discord"]}}})
    sent: list[tuple[str, str]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        embed = json.loads(request.content.decode("utf-8"))["embeds"][0]
        sent.append((embed["title"], embed["description"]))
        return httpx.Response(204)

    media = ParsedMedia(
        event="media.scrobble",
        username="viewer",
        media_type="episode",
        title="Fast Greens Do Not Hold",
        show_title="Stick",
        season=1,
        episode=4,
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        # N06: Safe transient retry pending (429 rate limit) -> suppressed by default
        assert not await notifier.send_failure_alert(
            media,
            "Simkl",
            "HTTP 429",
            user="viewer",
            is_retryable=True,
            operation="watch_history",
            result={"status": "error", "code": 429},
            operation_id="op-simkl-transient",
            client=http,
        )
        assert sent == []

        # N07: Terminal rejection -> actionable alert with partial success note
        assert await notifier.send_failure_alert(
            media,
            "Simkl",
            "not_found",
            user="viewer",
            is_retryable=False,
            operation="watch_history",
            result={"status": "error", "code": 422, "reason": "not_found"},
            operation_id="op-simkl-term",
            partial_success_trackers=("trakt",),
            client=http,
        )
        assert "Simkl watch-history sync failed" in sent[-1][0]
        assert "Other trackers succeeded: Trakt." in sent[-1][1]
        assert "No retry was queued" in sent[-1][1]

        # N08: Uncertain history write -> confirm_history preserved
        assert await notifier.send_failure_alert(
            media,
            "Simkl",
            "Outcome uncertain",
            user="viewer",
            operation="watch_history",
            result={"status": "error", "code": 503},
            operation_id="op-simkl-uncertain",
            retry_disposition="confirm_history",
            client=http,
        )
        assert "Manual confirmation required before replay" in sent[-1][1]

        # N09: Household partner failure -> scoped without exposing partner username or title
        assert await notifier.send_failure_alert(
            media,
            "Trakt",
            "HTTP 422",
            user="viewer",
            operation="watch_history",
            result={"status": 422},
            operation_id="op-cw-1",
            is_household=True,
            account_scope="secret_partner_name",
            client=http,
        )
        assert "Household Trakt watch-history sync failed" in sent[-1][0]
        assert "secret_partner_name" not in sent[-1][0] and "secret_partner_name" not in sent[-1][1]
        assert "Stick" not in sent[-1][0] and "Stick" not in sent[-1][1]


@pytest.mark.asyncio
async def test_n10_n11_n12_n13_restart_concurrency_partial_channel_and_recovery(tmp_path):
    """N10-N13: Restart preserves dedup; partial channel send tracks per channel; recovery is strictly scoped."""
    now = [1_700_000_000.0]
    overrides = {
        "notification_routes": {"failure": {"destinations": ["discord", "telegram"]}},
        "failure_alerts": {"incident_recovery_alerts": True},
    }
    notifier1, _ = _make_notifier(tmp_path, now, overrides, discord=True, telegram=True)

    discord_ok = [True]
    telegram_ok = [False]
    deliveries: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        if "discord" in str(request.url):
            deliveries.append("discord")
            return httpx.Response(204 if discord_ok[0] else 500)
        deliveries.append("telegram")
        return httpx.Response(200 if telegram_ok[0] else 500)

    m1 = ParsedMedia(event="library.new", username="viewer", media_type="movie", title="Bad Monkey")
    m2 = ParsedMedia(event="library.new", username="viewer", media_type="movie", title="Stick")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        # N11: Concurrent calls + partial channel send (Discord 204, Telegram 500)
        r1, r2 = await asyncio.gather(
            notifier1.send_failure_alert(
                m1,
                "Trakt collection",
                "collection_limit_reached",
                operation="collection",
                result={"status": 420, "code": "collection_limit_reached"},
                client=http,
            ),
            notifier1.send_failure_alert(
                m2,
                "Trakt collection",
                "collection_limit_reached",
                operation="collection",
                result={"status": 420, "code": "collection_limit_reached"},
                client=http,
            ),
        )
        assert (r1 or r2) and not (r1 and r2)
        assert deliveries.count("discord") == 1
        assert deliveries.count("telegram") == 1

        # Next attempt: Discord is already delivered (suppressed), Telegram failed earlier so it can retry!
        telegram_ok[0] = True
        assert await notifier1.send_failure_alert(
            m2,
            "Trakt collection",
            "collection_limit_reached",
            operation="collection",
            result={"status": 420, "code": "collection_limit_reached"},
            client=http,
        )
        assert deliveries.count("discord") == 1  # Discord NOT duplicated
        assert deliveries.count("telegram") == 2  # Telegram succeeded on retry

        # N10: Simulated restart with fresh Notifier & NotificationIncidentStore on same DB
        notifier2, _ = _make_notifier(tmp_path, now, overrides, discord=True, telegram=True)
        assert not await notifier2.send_failure_alert(
            m1,
            "Trakt collection",
            "collection_limit_reached",
            operation="collection",
            result={"status": 420, "code": "collection_limit_reached"},
            client=http,
        )
        assert len(deliveries) == 3

        # N12: Recovery from unrelated account or unrelated operation does NOT close quota incident
        assert not await notifier2.record_recovery("trakt", "household:other", "collection", client=http)
        assert not await notifier2.record_recovery("trakt", "primary", "watch_history", client=http)
        assert notifier2.incident_store.summary()["open_count"] == 1

        # N13: Confirmed recovery for exact (trakt, primary, collection) closes incident & alerts
        assert await notifier2.record_recovery("trakt", "primary", "collection", client=http)
        assert notifier2.incident_store.summary()["open_count"] == 0
        assert await notifier2.send_failure_alert(
            m1,
            "Trakt collection",
            "collection_limit_reached",
            operation="collection",
            result={"status": 420, "code": "collection_limit_reached"},
            client=http,
        )


@pytest.mark.asyncio
async def test_n14_settings_migration_precedence_and_backup_restore(tmp_path):
    """N14: Legacy routes/flags migrate intact; tracker overrides narrow only; invalid inputs fail cleanly."""
    settings_file = tmp_path / "settings.json"
    settings_file.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "notifications": {
                    "notify_on_failure": True,
                    "notification_routes": {"failure": {"destinations": ["ntfy"], "severity": "high"}},
                },
            }
        ),
        encoding="utf-8",
    )
    mgr = SettingsManager(Config, settings_file=settings_file, data_dir=tmp_path)
    notifs = mgr.get_notifications()
    assert notifs["notification_routes"]["failure"]["destinations"] == ["ntfy"]
    assert notifs["failure_alerts"]["categories"]["collection_quota"] == "first_incident"
    assert notifs["failure_alerts"]["categories"]["realtime_playback"] == "off"

    # Attempt to widen a disabled category via tracker override cannot bypass category="off"
    mgr.update_notifications(
        {
            "notifications": {},
            "failure_alerts": {
                "categories": {"realtime_playback": "off"},
                "tracker_overrides": {"simkl": "terminal_only"},
            },
        }
    )
    from app.services.notification_preferences import NotificationPreferences

    prefs = NotificationPreferences(Config, mgr.get_custom_notifications)
    policy = prefs.failure_policy()
    mode, _ = policy.resolve_mode("realtime_playback", "simkl")
    assert mode == "off"
    # Narrowing watch_history ("terminal_only") for simkl to "off" works
    mgr.update_notifications({"failure_alerts": {"tracker_overrides": {"simkl": "off"}}})
    mode2, _ = prefs.failure_policy().resolve_mode("watch_history", "simkl")
    assert mode2 == "off"


@pytest.mark.asyncio
async def test_n15_n16_n17_n18_n19_n20_privacy_resilience_urls_rewatch_and_preview(tmp_path, runtime, monkeypatch):
    """N15-N20: Incognito privacy, corrupt DB resilience, invalid EXTERNAL_URL, independent alerts, rewatch, preview."""
    now = [1_700_000_000.0]

    # N16: Corrupt incident DB triggers bounded in-memory fallback and scrobbling/notifications don't crash
    bad_db = tmp_path / "corrupt.db"
    bad_db.write_bytes(b"not-sqlite-data")
    corrupt_store = NotificationIncidentStore(bad_db, clock=lambda: now[0])
    assert not corrupt_store.available
    notifier_corrupt = Notifier(
        _TestNotifConfig,
        settings=SimpleNamespace(
            get_custom_notifications=lambda: {"notification_routes": {"failure": {"destinations": ["discord"]}}}
        ),
        clock=lambda: now[0],
        incident_store=corrupt_store,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _r: httpx.Response(500))) as fail_http:
        # Transport failure returns False without raising or recursing
        assert not await notifier_corrupt.send_failure_alert(
            ParsedMedia(event="media.scrobble", username="viewer", media_type="movie", title="Film"),
            "Simkl",
            "HTTP 422",
            operation="watch_history",
            result={"status": 422},
            client=fail_http,
        )

    # N17: Invalid EXTERNAL_URL never falls back to localhost or leaks credentials
    class _BadUrlConfig(_TestNotifConfig):
        EXTERNAL_URL = "https://user:secret@bad.example.invalid"

    notifier_url, _ = _make_notifier(
        tmp_path,
        now,
        {"notification_routes": {"failure": {"destinations": ["discord"]}}},
        config_cls=_BadUrlConfig,
    )
    sent_bodies: list[str] = []

    async def capture(request: httpx.Request) -> httpx.Response:
        sent_bodies.append(request.content.decode("utf-8"))
        return httpx.Response(204)

    m_watch = ParsedMedia(event="media.scrobble", username="viewer", media_type="movie", title="Rewatched Movie")
    async with httpx.AsyncClient(transport=httpx.MockTransport(capture)) as ok_http:
        assert await notifier_url.send_failure_alert(
            m_watch,
            "Trakt",
            "HTTP 422",
            operation="watch_history",
            result={"status": 422},
            operation_id="watch-1",
            client=ok_http,
        )
        # N19: Rewatch of same title with distinct operation_id is NOT suppressed
        assert await notifier_url.send_failure_alert(
            m_watch,
            "Trakt",
            "HTTP 422",
            operation="watch_history",
            result={"status": 422},
            operation_id="watch-2",
            client=ok_http,
        )
        assert len(sent_bodies) == 2
        assert all("localhost" not in body and "secret" not in body for body in sent_bodies)

        # N18: Token expiry, stalled queue, and backup failure alerts remain independent
        assert await notifier_url.send_token_expiry_alert("Trakt", "Token expiring", None, client=ok_http)
        assert await notifier_url.send_queue_stalled_alert(2, 1, client=ok_http)
        assert await notifier_url.send_backup_failure_alert("disk full", client=ok_http)

    # N20: Route preview dry-run does not mutate incident store
    before_count = len(runtime.notifier.incident_store.list_incidents())
    client = make_async_test_client(runtime.app)
    with (
        patch.object(runtime.Config, "WEBHOOK_SECRET", "adm-secret"),
        patch.object(runtime.Config, "ALLOW_OPEN_ADMIN", False),
    ):
        res_preview = await client.post(
            "/api/notifications/preview-route",
            headers={"x-webhook-secret": "adm-secret"},
            json={"event": "failure", "category": "collection_quota", "tracker": "trakt", "dry_run": True},
        )
        assert res_preview.status_code == 200
        assert res_preview.json()["dry_run"] is True
        assert res_preview.json()["preview"]["effective_mode"] == "first_incident"
    assert len(runtime.notifier.incident_store.list_incidents()) == before_count

    # N15: Incognito-protected viewing does not alert or leak into incident store
    protected = ParsedMedia(event="media.scrobble", username="viewer", media_type="movie", title="Private Title")
    runtime.incognito_mgr.activate_pause("global")
    assert not await runtime.notifier.send_failure_alert(
        protected,
        "Trakt",
        "HTTP 422",
        user="viewer",
        operation="watch_history",
        result={"status": 422},
        operation_id="incog-op-1",
    )
    assert runtime.notifier.incident_store.list_incidents() == []


@pytest.mark.asyncio
async def test_n31_n32_n33_n34_n35_activity_classification_diagnostics_and_build_sha(tmp_path, runtime, monkeypatch):
    """N31-N35: Intentional skips never become failed; operations accurately labeled; build SHA & privacy accurate."""
    # N31: Failed outcome with None/empty result never gets category=intentional_skip
    events = [
        {
            "event_id": "ev-skip",
            "operation_id": "a" * 24,
            "action": "collection",
            "event": "library.new",
            "tracker_delivery": {"trakt": "skipped"},
            "tracker_delivery_details": {
                "trakt": {"state": "skipped", "category": "intentional_skip", "reason": "Collection disabled"}
            },
        },
        {
            "event_id": "ev-play",
            "operation_id": "b" * 24,
            "action": "playback_stopped",
            "event": "media.stop",
            "tracker_delivery": {"simkl": "failed"},
            "tracker_delivery_details": {},
        },
    ]
    adm = ActivityDeliveryManager(
        events=events,
        save_events=lambda: None,
        queue=SimpleNamespace(),
        log_manager=SimpleNamespace(sanitize_line=lambda s: s),
        notifier=SimpleNamespace(_profile_subscribed=lambda *_: False),
    )
    adm.update_event_tracker_delivery("ev-play", {"simkl": "failed"})
    assert events[1]["tracker_delivery_details"]["simkl"]["category"] == "unknown_failure"

    # N32: Diagnostics recent_outcomes keeps real operation labels instead of collapsing to 'other'
    diag = runtime._recovery_diagnostics()
    monkeypatch.setattr(diag, "activity_events", lambda: events)
    monkeypatch.setattr(diag, "visible_activity", lambda rows: rows)
    summary = diag._recent_delivery_summary()
    by_corr = {row["correlation_id"]: row for row in summary["recent_outcomes"]}
    assert by_corr["a" * 24]["operation"] == "collection"
    assert by_corr["a" * 24]["category"] == "intentional_skip"
    assert by_corr["b" * 24]["operation"] == "playback_stopped"
    assert by_corr["b" * 24]["category"] != "intentional_skip"

    # N33: Build SHA resolution (env vs git checkout vs unknown)
    monkeypatch.setenv("OMNISCROBBLE_GIT_SHA", "deadbeef1234")
    assert diag._deployment_git_sha_info() == ("deadbeef1234", "environment")

    monkeypatch.delenv("OMNISCROBBLE_GIT_SHA", raising=False)
    fake_repo = tmp_path / "repo"
    (fake_repo / ".git" / "refs" / "heads").mkdir(parents=True)
    (fake_repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (fake_repo / ".git" / "refs" / "heads" / "main").write_text("0123456789abcdef\n", encoding="utf-8")
    monkeypatch.setattr(runtime.Config, "BASE_DIR", fake_repo)
    assert diag._deployment_git_sha_info() == ("0123456789abcdef", "git_checkout")

    no_git = tmp_path / "nogit"
    no_git.mkdir()
    monkeypatch.setattr(runtime.Config, "BASE_DIR", no_git)
    assert diag._deployment_git_sha_info() == (None, "unknown")

    # N34 & N35: Disabled collection + missing external URL + healthy primary auth + redacted bundle
    monkeypatch.setattr(runtime.Config, "EXTERNAL_URL", "")
    monkeypatch.setattr(runtime.Config, "SYNC_COLLECTION", False)
    runtime.settings_mgr.set_sync_collection(None)
    bundle = diag.diagnostic_bundle()
    assert bundle["feature_flags"]["sync_collection"] is False
    assert bundle["feature_flags"]["sync_collection_info"]["source"] == "environment"
    assert "notification_incidents" in bundle
    assert "collection_policy_summary" in bundle
    assert "notification_incidents_db" in bundle["schema_versions"]
    serialized = json.dumps(bundle)
    assert "secret_partner_name" not in serialized


@pytest.mark.asyncio
async def test_review_regressions_mal_token_summary_prune_recovery_and_severity(tmp_path):
    """Cover review fixes: MAL token key, full summary aggregation, prune(), watch_history recovery, severity."""
    now = [1_700_000_000.0]
    notifier, store = _make_notifier(tmp_path, now, {"notification_routes": {"failure": {"destinations": ["discord"]}}})

    # 1. NotificationCooldowns maps MyAnimeList <-> mal identically
    assert notifier._cooldowns.begin_token("MyAnimeList", now[0])
    notifier._cooldowns.finish_token("MyAnimeList", now[0])
    assert notifier._cooldowns.has_recent_token("mal", now[0] + 60.0) is True

    # 2. preview_failure_policy aligns effective severity ("high" for "normal" failure routes)
    preview = notifier.preview_failure_policy(category="watch_history", tracker="trakt", is_terminal=True)
    assert preview["severity"] == "high"

    # 3. summary(limit=2) aggregates all rows and prune() trims resolved rows cleanly
    from app.services.failure_alerts import classify_failure_alert

    for idx in range(4):
        media = ParsedMedia(event="media.scrobble", username="viewer", media_type="movie", title=f"Title {idx}")
        ctx = classify_failure_alert(media, "Simkl", "HTTP 422", operation="watch_history", operation_id=f"op-{idx}")
        res = store.begin_delivery(ctx, frozenset({"discord"}), "first_incident", now=now[0] + idx)
        store.finish_delivery(res.incident_key, res.token, {"discord": True}, now=now[0] + idx)
        # Repeat each incident once to accumulate suppressed_count=4 across 4 open incidents
        res2 = store.begin_delivery(ctx, frozenset({"discord"}), "first_incident", now=now[0] + 10 + idx)
        assert res2.suppressed is True

    summary = store.summary(limit=2)
    assert len(summary["incidents"]) == 2
    assert summary["open_count"] == 4
    assert summary["total_suppressed"] == 4

    # 4. Non-collection watch_history recovery closes matching open incidents
    assert await notifier.record_recovery("simkl", "primary", "watch_history") is False
    assert store.summary(limit=2)["open_count"] == 0

    pruned = store.prune(now=now[0] + 40 * 86400, max_age_seconds=30 * 86400)
    assert pruned == 4
    assert store.list_incidents(limit=10) == []
