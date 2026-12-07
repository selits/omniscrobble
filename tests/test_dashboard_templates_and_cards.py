"""Tests for CQ-033 feature modal/card templates, typed view models, and HTML escaping."""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.config import Config
from app.runtime import COMPONENTS_DIR, load_dashboard_template
from app.services.dashboard_cards import (
    ActivePlaybackCardView,
    AnalyticsCardView,
    ArrBridgeCardView,
    CowatchAccountView,
    CowatchCardView,
    EcosystemCardView,
    HouseholdRuleView,
    ReconciliationCardView,
    WebhookSectionView,
    build_multi_tracker_hub_view,
    render_active_playback_card,
    render_analytics_card,
    render_arr_bridge_card,
    render_cowatch_card,
    render_ecosystem_card,
    render_multi_tracker_hub_card,
    render_reconciliation_card,
    render_webhook_section,
)
from app.services.dashboard_cards.html_utils import CARDS_TEMPLATES_DIR, load_card_template
from app.services.dashboard_renderer import DashboardRenderer
from app.services.dashboard_view import DashboardScope, DashboardViewBuilder

XSS_PAYLOAD = '<script>alert("xss")</script>'
ATTR_BREAKOUT = '"><img src=x onerror=alert(1)>'


def test_feature_modal_templates_assemble_completely_without_leftover_markers() -> None:
    modals_dir = COMPONENTS_DIR / "modals"
    assert modals_dir.is_dir()
    modal_partials = sorted(p.stem for p in modals_dir.glob("*.html"))
    assert len(modal_partials) >= 12

    modals_manifest = (COMPONENTS_DIR / "modals.html").read_text(encoding="utf-8")
    for stem in modal_partials:
        assert f"<!-- COMPONENT:modals/{stem} -->" in modals_manifest

    assembled = load_dashboard_template()
    assert "<!-- COMPONENT:" not in assembled

    expected_modal_ids = [
        "incognito-modal",
        "command-palette-modal",
        "unlock-modal",
        "scrobble-modal",
        "diagnostics-modal",
        "logs-modal",
        "test-modal",
        "reconcile-modal",
        "settings-modal",
        "reconcile-settings-modal",
        "arr-modal",
        "add-arr-modal",
        "simkl-modal",
        "anilist-modal",
        "mal-modal",
        "household-rule-modal",
        "webhook-debugger-modal",
        "omniwrapped-modal",
        "cross-sync-modal",
        "theme-modal",
        "shortcuts-modal",
        "watch-list-modal",
        "account-modal",
    ]
    for modal_id in expected_modal_ids:
        assert f'id="{modal_id}"' in assembled


def test_template_loader_blocks_path_traversal_and_cycles(tmp_path: Path) -> None:
    templates_dir = tmp_path / "templates"
    components_dir = templates_dir / "dashboard"
    components_dir.mkdir(parents=True)
    (templates_dir / "secret.html").write_text("SECRET", encoding="utf-8")

    # Path traversal attempt
    (templates_dir / "dashboard.html").write_text("<!-- COMPONENT:../secret -->", encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid dashboard template component name"):
        load_dashboard_template(templates_dir=templates_dir, components_dir=components_dir)

    # Cyclic include attempt
    (templates_dir / "dashboard.html").write_text("<!-- COMPONENT:a -->", encoding="utf-8")
    (components_dir / "a.html").write_text("<!-- COMPONENT:b -->", encoding="utf-8")
    (components_dir / "b.html").write_text("<!-- COMPONENT:a -->", encoding="utf-8")
    with pytest.raises(ValueError, match="Cyclic dashboard template component include"):
        load_dashboard_template(templates_dir=templates_dir, components_dir=components_dir)

    # Card template traversal attempt
    with pytest.raises(ValueError, match="escapes cards directory"):
        load_card_template("../dashboard_content.html")


def test_all_card_templates_exist_and_typed_views_match_renderer_facade() -> None:
    assert CARDS_TEMPLATES_DIR.is_dir()
    renderer = DashboardRenderer(Config)
    mask = lambda u: f"masked:{u or ''}"  # noqa: E731

    # Webhook section
    wh_html = renderer.render_webhook_section("https://a/p", "https://a/j", "https://a/e", "https://m", is_admin=True)
    wh_typed = render_webhook_section(
        WebhookSectionView("https://a/p", "https://a/j", "https://a/e", "https://m", is_admin=True)
    )
    assert wh_html == wh_typed

    # Active playback
    raw_session = {
        "state": "playing",
        "username": "alice",
        "player": "Apple TV",
        "device": "Living Room",
        "title": "Severance S02E01",
        "trakt_url": "https://trakt.tv/shows/severance",
        "progress": 42.5,
        "remaining_str": "20m left",
        "poster_url": "https://img.example/poster.jpg",
    }
    assert renderer.render_active_playback_card([raw_session], None, is_admin=True) == render_active_playback_card(
        ActivePlaybackCardView.from_raw([raw_session], None, is_admin=True)
    )

    # Co-watch & household
    cw_args = dict(
        cw_user="partner1",
        cw_user_display="partner1",
        cw_shows=["Severance"],
        cw_devices=["Apple TV"],
        configured_users=[{"username": "alice", "is_default": True, "authenticated": True}],
        cw_trackers={"trakt": {"authenticated": True}, "simkl": {"authenticated": False}},
        sonarr_configured=True,
        cowatch_movies=True,
        is_admin=True,
        is_demo=False,
        raw_username="alice",
        household_rules=[
            {
                "id": "rule-1",
                "name": "Living Room",
                "enabled": True,
                "targets": ["partner1"],
                "devices": ["Apple TV"],
                "shows": ["Severance"],
                "media_types": ["episode"],
            }
        ],
    )
    facade_cw = renderer.render_cowatch_card(mask_username_fn=mask, **cw_args)
    typed_cw = render_cowatch_card(
        CowatchCardView(
            cw_user="partner1",
            cw_user_display="partner1",
            cw_shows=("Severance",),
            cw_devices=("Apple TV",),
            configured_users=(CowatchAccountView(username="alice", is_default=True, authenticated=True),),
            cw_trackers=cw_args["cw_trackers"],
            sonarr_configured=True,
            cowatch_movies=True,
            is_admin=True,
            is_demo=False,
            raw_username="alice",
            household_rules=(
                HouseholdRuleView(
                    id="rule-1",
                    name="Living Room",
                    enabled=True,
                    targets=("partner1",),
                    devices=("Apple TV",),
                    shows=("Severance",),
                    media_types=("episode",),
                ),
            ),
        ),
        mask_username_fn=mask,
    )
    assert facade_cw == typed_cw

    # Reconciliation
    sync_status = {"plex_configured": True, "plex_connected": True, "diff_count": 3, "interval_minutes": 15}
    bg_state = {"last_run_status": "success", "last_run_timestamp": "2026-12-01T10:00:00Z"}
    assert renderer.render_reconciliation_card(
        sync_status, bg_state, 24, True, "https://github.com/selits/omniscrobble"
    ) == render_reconciliation_card(
        ReconciliationCardView.from_raw(
            sync_status,
            bg_state,
            bg_interval_hours=24,
            is_admin=True,
            repo_url="https://github.com/selits/omniscrobble",
        )
    )

    # Ecosystem
    eco_data = {
        "healthy_count": 1,
        "total_count": 1,
        "servers": [{"id": "plex", "name": "Plex", "category": "Media", "status": "connected", "details": "OK"}],
    }
    assert renderer.render_ecosystem_card(eco_data, True) == render_ecosystem_card(
        EcosystemCardView.from_raw(eco_data, is_admin=True)
    )

    # Multi-tracker hub
    trk_status = {"trackers": {"trakt": {"authenticated": True, "user": "alice"}}}
    settings_mock = MagicMock()
    settings_mock.is_tracker_enabled.return_value = True
    scoped_renderer = DashboardRenderer(Config, settings=settings_mock)
    assert scoped_renderer.render_multi_tracker_hub_card(
        trk_status, True, False, True, mask
    ) == render_multi_tracker_hub_card(
        build_multi_tracker_hub_view(
            trk_status,
            is_admin=True,
            is_demo=False,
            trakt_authenticated=True,
            anime_auto_detect=bool(Config.ANIME_AUTO_DETECT),
            is_tracker_enabled_fn=settings_mock.is_tracker_enabled,
            mask_username_fn=mask,
        )
    )

    # Arr bridge
    arr_status = {"configured": True, "sonarr_configured": True, "sonarr_connected": True}
    assert renderer.render_arr_bridge_card(
        arr_status, True, "https://github.com/selits/omniscrobble"
    ) == render_arr_bridge_card(
        ArrBridgeCardView.from_raw(
            arr_status,
            notify_on_add=bool(Config.ARR_NOTIFY_ON_ADD),
            is_admin=True,
            repo_url="https://github.com/selits/omniscrobble",
        )
    )

    # Analytics
    analytics = {
        "total_watch_formatted": "12h 30m",
        "total_scrobbles": 10,
        "unique_titles": 8,
        "movies_watched": 4,
        "episodes_watched": 6,
        "ratings_submitted": 2,
        "solo_hours": 10.0,
        "cowatch_hours": 2.5,
        "cowatch_ratio_percent": 20,
        "server_distribution": {"Plex": 100},
        "top_shows": [{"show": "Severance", "episodes": 6}],
        "top_genres": [{"genre": "Sci-Fi"}],
    }
    assert renderer.render_analytics_card(analytics, True) == render_analytics_card(
        AnalyticsCardView.from_raw(analytics, is_admin=True)
    )


def test_card_renderers_escape_untrusted_text_and_attributes() -> None:
    settings_mock = MagicMock()
    settings_mock.is_tracker_enabled.return_value = True
    renderer = DashboardRenderer(Config, settings=settings_mock)
    mask = lambda u: str(u or "")  # noqa: E731

    webhook_html = renderer.render_webhook_section(
        f"https://example.invalid/webhook?token={ATTR_BREAKOUT}",
        f"https://example.invalid/jf?token={XSS_PAYLOAD}",
        f"https://example.invalid/emby?token={ATTR_BREAKOUT}",
        f"https://masked/{XSS_PAYLOAD}",
        is_admin=True,
    )
    assert "<script>" not in webhook_html
    assert "onerror=alert(1)>" not in webhook_html
    assert "&quot;&gt;&lt;img" in webhook_html

    cowatch_html = renderer.render_cowatch_card(
        cw_user=f"partner'{XSS_PAYLOAD}",
        cw_user_display=XSS_PAYLOAD,
        cw_shows=[XSS_PAYLOAD],
        cw_devices=[ATTR_BREAKOUT],
        configured_users=[{"username": XSS_PAYLOAD, "authenticated": True}],
        cw_trackers={"trakt": {"authenticated": True}, "simkl": {"authenticated": True}},
        sonarr_configured=False,
        cowatch_movies=True,
        is_admin=True,
        is_demo=False,
        raw_username=XSS_PAYLOAD,
        mask_username_fn=mask,
        household_rules=[
            {
                "id": f"id'{ATTR_BREAKOUT}",
                "name": XSS_PAYLOAD,
                "enabled": True,
                "targets": [XSS_PAYLOAD],
                "devices": [ATTR_BREAKOUT],
                "shows": [XSS_PAYLOAD],
                "media_types": [XSS_PAYLOAD],
            }
        ],
    )
    assert "<script>" not in cowatch_html
    assert "<img src=x" not in cowatch_html

    hub_html = renderer.render_multi_tracker_hub_card(
        {"trackers": {"trakt": {"authenticated": True, "user": XSS_PAYLOAD}}},
        is_admin=True,
        is_demo=False,
        trakt_authenticated=True,
        mask_username_fn=mask,
    )
    assert "<script>" not in hub_html
    assert "&lt;script&gt;" in hub_html

    arr_html = renderer.render_arr_bridge_card(
        {
            "configured": True,
            "overseerr_configured": True,
            "overseerr_connected": True,
            "overseerr_app_name": XSS_PAYLOAD,
        },
        is_admin=True,
        repo_url=f"javascript:alert(1){ATTR_BREAKOUT}",
    )
    assert "<script>" not in arr_html
    assert "javascript:alert" not in arr_html

    analytics_html = renderer.render_analytics_card(
        {
            "total_watch_formatted": XSS_PAYLOAD,
            "server_distribution": {XSS_PAYLOAD: 100},
            "top_shows": [{"show": XSS_PAYLOAD, "episodes": 3}],
            "top_genres": [{"genre": ATTR_BREAKOUT}],
        },
        is_admin=True,
    )
    assert "<script>" not in analytics_html
    assert "<img src=x" not in analytics_html

    reconcile_html = renderer.render_reconciliation_card(
        {"plex_configured": True, "active_server": XSS_PAYLOAD},
        {"last_run_timestamp": XSS_PAYLOAD, "next_scheduled_run": ATTR_BREAKOUT, "last_run_status": XSS_PAYLOAD},
        bg_interval_hours=12,
        is_admin=True,
        repo_url="javascript:alert(1)",
    )
    assert "<script>" not in reconcile_html
    assert "<img src=x" not in reconcile_html


@pytest.mark.asyncio
async def test_dashboard_view_builder_escapes_user_and_config_replacements(runtime) -> None:
    rt = runtime
    rt.config.PLEX_ALLOWED_USERS = [XSS_PAYLOAD]
    rt.config.ALLOWED_LIBRARIES = [ATTR_BREAKOUT]
    rt.config.CO_WATCH_USER = XSS_PAYLOAD
    rt.trakt.is_authenticated = MagicMock(return_value=True)
    rt.trakt.get_token_info = MagicMock(return_value={"healthy": True, "days_remaining": 30})
    rt.user_mgr.is_user_authenticated = MagicMock(return_value=True)

    builder = DashboardViewBuilder(
        config=rt.config,
        trackers=rt.application_services.trackers,
        sonarr=rt.sonarr,
        settings_mgr=rt.settings_mgr,
        user_mgr=rt.user_mgr,
        queue_mgr=rt.queue_mgr,
        notifier=rt.notifier,
        playback_mgr=rt.playback_mgr,
        cowatch_mgr=rt.cowatch_mgr,
        household_mgr=rt.household_mgr,
        reverse_sync_mgr=rt.reverse_sync_mgr,
        cloud_sync_mgr=rt.cloud_sync_mgr,
        analytics_mgr=rt.analytics_mgr,
        arr_bridge=rt.arr_bridge,
        multi_tracker=rt.multi_tracker,
        dashboard_renderer=rt.dashboard_renderer,
        demo_mgr=rt.demo_mgr,
        recent_events=[],
        scrobble_stats={"total": 0, "movies": 0, "episodes": 0, "ratings": 0, "collections": 0},
        get_cached_trakt_profile=AsyncMock(return_value={"username": XSS_PAYLOAD}),
        get_uptime_str=lambda: "1m",
        mask_username=rt.mask_username,
        APP_VERSION="3.5.0",
        repo_url="https://github.com/selits/omniscrobble",
    )
    view = await builder.gather(
        DashboardScope(
            is_demo=False,
            is_admin=True,
            principal=None,
            base_url="http://testserver:8000/",
            scheme="http",
            port=8000,
            is_https=False,
        )
    )
    for key in (
        "{{STATUS_BADGE}}",
        "{{ACCOUNT_DISPLAY}}",
        "{{ALLOWED_USERS_DISPLAY}}",
        "{{ALLOWED_LIBS_DISPLAY}}",
        "{{SCROBBLE_BADGE_COWATCH}}",
    ):
        assert "<script>" not in view.replacements[key], f"Unescaped script in {key}"
        assert "<img src=x" not in view.replacements[key], f"Unescaped attr in {key}"


def _context_scoped_css_selectors(css_text: str) -> dict[str, list[str]]:
    clean = re.sub(r"/\*.*?\*/", "", css_text, flags=re.S)
    tokens = re.split(r"([{}])", clean)
    stack: list[str | tuple[str, str]] = ["ROOT"]
    buf = ""
    by_ctx: dict[str, list[str]] = {}
    for tok in tokens:
        if tok == "{":
            header = buf.strip()
            buf = ""
            if header.startswith("@"):
                stack.append(header)
            else:
                stack.append(("RULE", header))
        elif tok == "}":
            buf = ""
            top = stack.pop()
            if isinstance(top, tuple) and top[0] == "RULE":
                ctx = " | ".join(item for item in stack if isinstance(item, str))
                by_ctx.setdefault(ctx, []).append(top[1])
        else:
            buf += tok
    return by_ctx


def test_dashboard_css_has_no_context_duplicates_or_dead_utilities() -> None:
    root = Path(__file__).resolve().parents[1]
    dashboard_css = (root / "app" / "static" / "dashboard.css").read_text(encoding="utf-8")
    theme_css = (root / "app" / "static" / "dashboard-theme.css").read_text(encoding="utf-8")

    for name, css_text in (("dashboard.css", dashboard_css), ("dashboard-theme.css", theme_css)):
        for ctx, selectors in _context_scoped_css_selectors(css_text).items():
            dups = {sel: cnt for sel, cnt in Counter(selectors).items() if cnt > 1}
            assert not dups, f"Duplicate CSS selectors in {name} ({ctx}): {dups}"

    # Verify no unused .u-* utility classes remain in dashboard.css
    corpus_files = (
        list((root / "app" / "templates").rglob("*.html"))
        + list((root / "app" / "static" / "dashboard_modules").glob("*.js"))
        + list((root / "app").rglob("*.py"))
        + [root / "scripts" / "generate_static_demo.py"]
    )
    corpus = "\n".join(p.read_text(encoding="utf-8", errors="ignore") for p in corpus_files)
    defined_utilities = sorted(set(re.findall(r"\.(u-[a-z0-9-]+)\b", dashboard_css)))
    unused_utilities = [u for u in defined_utilities if u not in corpus]
    assert not unused_utilities, f"Unused .u-* utilities in dashboard.css: {unused_utilities}"

    # Ensure theme tokens and accessibility media rules remain present
    for required_theme in (
        "html.theme-light",
        "html.theme-slate",
        "html.theme-oled",
        "html.theme-nord",
        "html.theme-catppuccin",
        "html.theme-tokyonight",
        "html.theme-dracula",
        "html.theme-emerald",
        "html.theme-rosepine",
        "html.high-contrast",
        "html.reduce-motion",
        "html.density-compact",
    ):
        assert required_theme in theme_css
