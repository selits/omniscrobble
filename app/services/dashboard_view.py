"""Typed dashboard presentation gathering over explicit per-application services."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app.services.dashboard_cards.html_utils import esc
from app.services.retained_activity import project_dashboard_activity
from app.services.url_resolver import ExternalUrlResolver
from app.services.user_manager import is_valid_named_profile

if TYPE_CHECKING:
    from app.clients.sonarr_client import SonarrClient
    from app.config import Config
    from app.dependencies import TrackerClients
    from app.services.analytics_manager import AnalyticsManager
    from app.services.arr_bridge import ArrBridgeManager
    from app.services.cloud_sync_manager import CloudSyncManager
    from app.services.dashboard_auth_manager import DashboardPrincipal
    from app.services.dashboard_renderer import DashboardRenderer
    from app.services.demo_manager import DemoManager
    from app.services.household_manager import HouseholdManager
    from app.services.multi_tracker import MultiTrackerManager
    from app.services.notifier import Notifier
    from app.services.playback_manager import PlaybackManager
    from app.services.queue_manager import QueueManager
    from app.services.reverse_sync_manager import ReverseSyncManager
    from app.services.settings_manager import SettingsManager
    from app.services.user_manager import UserClientManager


@dataclass(frozen=True)
class DashboardScope:
    is_demo: bool
    is_admin: bool
    principal: DashboardPrincipal | None
    base_url: str
    scheme: str
    port: int | None
    is_https: bool


@dataclass(frozen=True)
class DashboardStats:
    total: int
    movies: int
    episodes: int
    ratings: int
    collections: int


@dataclass(frozen=True)
class DashboardActivityView:
    rows: str
    page_info: str
    page_num: str
    next_disabled: str


@dataclass(frozen=True)
class DashboardCards:
    playback: str
    webhooks: str
    ecosystem: str
    trackers: str
    acquisition: str
    household: str
    analytics: str
    reconciliation: str
    backup: str


@dataclass(frozen=True)
class DashboardViewData:
    """Presentation values; raw service responses are not exposed on this view."""

    is_admin: bool
    is_demo: bool
    member_profile: str | None
    pending_queue: int
    stats: DashboardStats
    activity: DashboardActivityView
    cards: DashboardCards
    replacements: dict[str, str]


@dataclass(kw_only=True)
class DashboardViewBuilder:
    config: type[Config]
    trackers: TrackerClients
    sonarr: SonarrClient
    settings_mgr: SettingsManager
    user_mgr: UserClientManager
    queue_mgr: QueueManager
    notifier: Notifier
    playback_mgr: PlaybackManager
    cowatch_mgr: HouseholdManager
    household_mgr: HouseholdManager
    reverse_sync_mgr: ReverseSyncManager
    cloud_sync_mgr: CloudSyncManager
    analytics_mgr: AnalyticsManager
    arr_bridge: ArrBridgeManager
    multi_tracker: MultiTrackerManager
    dashboard_renderer: DashboardRenderer
    demo_mgr: DemoManager
    recent_events: Collection[dict[str, Any]]
    scrobble_stats: dict[str, int]
    get_cached_trakt_profile: Callable[[], Awaitable[dict[str, Any] | None]]
    get_uptime_str: Callable[[], str]
    mask_username: Callable[[str | None], str]
    APP_VERSION: str
    repo_url: str
    project_activity: Callable[[list[dict[str, Any]]], list[dict[str, Any]]] = list

    async def gather(self, scope: DashboardScope) -> DashboardViewData:
        is_demo = scope.is_demo
        principal = None if is_demo else scope.principal
        member_profile = principal.username if principal and principal.role == "member" else None
        raw_username: str | None
        display_username: str | None
        if is_demo:
            is_admin = True
            auth_status = True
            raw_username = "demo_viewer"
            display_username = "demo_viewer"
            pending_queue = 0
            notif_summary = "Discord, Telegram"
            allowed_users_display = "demo_viewer, demo_partner"
            allowed_libs_display = "Movies, TV Shows, Anime"
            token_health_str = "Healthy • Auto-renews in 84d"
            token_health_class = "healthy"
            status_badge = (
                '<span role="status" style="background:#047857;co'
                "lor:#fff;padding:6px 14px;border-radius:9999px;f"
                'ont-size:12px;font-weight:600;">Connected as @de'
                "mo_viewer &bull; Demo</span>"
            )
            admin_btn = (
                '<span style="font-size:12px;color:#38bdf8;backgr'
                "ound:#1e293b;border:1px solid #334155;padding:4p"
                'x 10px;border-radius:6px;font-weight:600;">👑 Dem'
                "o Admin</span>"
            )
            full_webhook_url = "https://plex.example.com/webhook?token=demo_webhook_secret_xyz"
            full_jellyfin_url = "https://jellyfin.example.com/webhook/jellyfin?token=demo_webhook_secret_xyz"
            full_emby_url = "https://emby.example.com/webhook/emby?token=demo_webhook_secret_xyz"
            masked_webhook_url = full_webhook_url
            demo_banner = (
                '<div style="background:linear-gradient(90deg, #1'
                "e3a8a, #0284c7);color:#ffffff;padding:12px 18px;"
                "border-radius:10px;margin-bottom:20px;display:fl"
                "ex;justify-content:space-between;align-items:cen"
                "ter;box-shadow:0 4px 6px -1px rgba(0,0,0,0.3);fl"
                'ex-wrap:wrap;gap:10px;"><div style="display:flex'
                ';align-items:center;gap:10px;"><span style="font'
                '-size:18px;">🎭</span><div><strong style="color:#'
                'ffffff;">Demo Mode Active:</strong><span style="'
                'color:#e0f2fe;font-size:13px;margin-left:4px;">S'
                "imulated authenticated view with mock informatio"
                "n. No real accounts or tokens are exposed.</span"
                '></div></div><a href="/" style="background:rgba('
                "255,255,255,0.2);color:#ffffff;text-decoration:n"
                "one;padding:5px 12px;border-radius:6px;font-weig"
                "ht:600;font-size:12px;transition:background 0.15"
                's;" onmouseover="this.style.background=\'rgba(255'
                ',255,255,0.3)\'" onmouseout="this.style.backgroun'
                "d='rgba(255,255,255,0.2)'\">Exit Demo &rarr;</a><"
                "/div>"
            )
            demo_header_btn = (
                '<a href="/" class="btn-sm" style="background:#03'
                "69a1;border:1px solid #38bdf8;color:#ffffff;text"
                "-decoration:none;font-weight:600;display:inline-"
                "flex;align-items:center;gap:5px;transition:opaci"
                "ty 0.15s;\" onmouseover=\"this.style.opacity='0.9'"
                '" onmouseout="this.style.opacity=\'1\'" title="Exi'
                't demo mode">✕ Exit Demo</a>'
            )
            demo_footer_link = '<a href="/" style="color:#38bdf8;text-decoration:none;font-weight:600;">Exit Demo</a>'
        else:
            demo_banner = ""
            demo_header_btn = (
                '<a href="{{ROOT_PATH}}/demo" class="btn-sm" style="background'
                ":#1e293b;border:1px solid #334155;color:#94a3b8;"
                "text-decoration:none;font-weight:600;display:inl"
                "ine-flex;align-items:center;gap:5px;transition:c"
                'olor 0.15s, border-color 0.15s;" onmouseover="th'
                "is.style.color='#f8fafc';this.style.borderColor="
                "'#475569'\" onmouseout=\"this.style.color='#94a3b8"
                "';this.style.borderColor='#334155'\" title=\"Previ"
                'ew dashboard with mock data">🎭 Demo</a>'
            )
            demo_footer_link = (
                '<a href="{{ROOT_PATH}}/demo" style="color: #64748b; text-deco'
                "ration: none; font-weight: 500; transition: colo"
                'r 0.15s;" onmouseover="this.style.color=\'#f8fafc'
                "'\" onmouseout=\"this.style.color='#64748b'\">🎭 Dem"
                "o Mode</a>"
            )
            is_admin = scope.is_admin
            member_valid = bool(member_profile and is_valid_named_profile(member_profile))
            dashboard_trakt = (
                self.user_mgr.get_client(member_profile)
                if member_valid
                else (None if member_profile else self.trackers.trakt)
            )
            auth_status = dashboard_trakt.is_authenticated() if dashboard_trakt is not None else False
            profile = await self.get_cached_trakt_profile() if is_admin and auth_status and not member_profile else None
            raw_username = member_profile or (profile.get("username") if profile else None)

            display_username = raw_username if is_admin else self.mask_username(raw_username)
            pending_queue = (
                0 if member_profile or self.queue_mgr._future_schema_version else self.queue_mgr.get_pending_count()
            )

            notif_status = self.notifier.get_status()
            enabled_notifs = []
            if notif_status.get("discord"):
                enabled_notifs.append("Discord")
            if notif_status.get("telegram"):
                enabled_notifs.append("Telegram")
            if notif_status.get("ntfy"):
                enabled_notifs.append("Ntfy")
            if notif_status.get("pushover"):
                enabled_notifs.append("Pushover")
            notif_summary = ", ".join(enabled_notifs) if enabled_notifs else "Off"

            # Library filtering display
            allowed_libs = self.settings_mgr.get_allowed_libraries()
            if allowed_libs:
                allowed_libs_display = ", ".join(allowed_libs)
            elif self.config.EXCLUDED_LIBRARIES:
                allowed_libs_display = "All except " + ", ".join(self.config.EXCLUDED_LIBRARIES)
            else:
                allowed_libs_display = "All Libraries"

            # Token health calculation
            token_info = dashboard_trakt.get_token_info() if dashboard_trakt is not None else {}
            if auth_status:
                if token_info.get("reauth_required") or token_info.get("auth_state") == "reauth_required":
                    token_health_str = "Reauthorization Required"
                    token_health_class = "expired"
                elif token_info.get("healthy"):
                    days = token_info.get("days_remaining", 0)
                    token_health_str = f"Healthy • Auto-renews in {days}d"
                    token_health_class = "healthy"
                else:
                    token_health_str = "Token Expired / Refresh Needed"
                    token_health_class = "expired"
            else:
                token_health_str = "Not Linked"
                token_health_class = "unlinked"

            # Header status badge
            trakt_enabled = self.settings_mgr.is_tracker_enabled("trakt")
            if auth_status:
                display_username_esc = esc(display_username) if display_username else ""
                user_label = f"Connected as @{display_username_esc}" if display_username_esc else "Connected"
                if not trakt_enabled:
                    paused_label = f"Paused (@{display_username_esc})" if display_username_esc else "Trakt Paused"
                    if is_admin:
                        status_badge = (
                            '<a href="#settings-section-trakt" onclick="openS'
                            "ettingsModal('trackers', 'trakt'); return false;"
                            '" class="header-status-badge is-paused">⏸️ '
                            f"{paused_label}"
                            " &bull; Manage</a>"
                        )
                    else:
                        status_badge = (
                            '<a href="javascript:void(0)" onclick="openUnlock'
                            'Modal()" class="header-status-badge is-locked" t'
                            'itle="Click to unlock admin access">⏸️ '
                            f"{paused_label}"
                            " &bull; 🔒 Locked</a>"
                        )
                elif is_admin:
                    status_badge = (
                        '<a href="#settings-section-trakt" onclick="openS'
                        "ettingsModal('trackers', 'trakt'); return false;"
                        '" class="header-status-badge is-connected">'
                        f"{user_label}"
                        " &bull; Manage</a>"
                    )
                else:
                    status_badge = (
                        '<a href="javascript:void(0)" onclick="openUnlock'
                        'Modal()" class="header-status-badge is-locked" t'
                        'itle="Click to unlock admin access">'
                        f"{user_label}"
                        " &bull; 🔒 Locked</a>"
                    )
            else:
                if is_admin:
                    status_badge = (
                        '<a href="/auth" class="header-status-badge is-di'
                        'sconnected">Not Connected &bull; Link Trakt &rar'
                        "r;</a>"
                    )
                else:
                    status_badge = (
                        '<a href="javascript:void(0)" onclick="openUnlock'
                        'Modal()" class="header-status-badge is-locked" t'
                        'itle="Click to unlock admin access">Not Connecte'
                        "d &bull; 🔒 Unlock &rarr;</a>"
                    )

            # Admin header controls
            if self.config.WEBHOOK_SECRET:
                if is_admin:
                    admin_btn = (
                        '<button onclick="lockAdmin()" class="btn-sm" sty'
                        'le="background:#334155;color:#f87171;font-weight'
                        ':600;border:1px solid #475569;">🔒 Lock Admin</bu'
                        "tton>"
                    )
                else:
                    admin_btn = (
                        '<button onclick="openUnlockModal()" class="btn-s'
                        'm" style="background:#2563eb;color:#fff;font-wei'
                        'ght:600;">🔓 Unlock Admin</button>'
                    )
            else:
                admin_btn = (
                    '<span style="font-size:12px;color:#94a3b8;backgr'
                    "ound:#1e293b;padding:4px 10px;border-radius:6px;"
                    'border:1px solid #334155;">Open Mode</span>'
                )

            # Allowed Plex Users display
            allowed_users = self.settings_mgr.get_allowed_users()
            if allowed_users:
                if is_admin:
                    allowed_users_display = ", ".join(allowed_users)
                else:
                    allowed_users_display = ", ".join(self.mask_username(u) for u in allowed_users)
            else:
                allowed_users_display = "All Users"

            # Base URL for webhooks
            url_resolver = ExternalUrlResolver(self.config, self.settings_mgr)
            base_url = url_resolver.configured_base_url()
            webhook_query = {"token": self.config.WEBHOOK_SECRET} if self.config.WEBHOOK_SECRET else None
            if base_url and self.config.WEBHOOK_SECRET:
                full_webhook_url = url_resolver.build("/webhook", query=webhook_query) or ""
                full_jellyfin_url = url_resolver.build("/webhook/jellyfin", query=webhook_query) or ""
                full_emby_url = url_resolver.build("/webhook/emby", query=webhook_query) or ""
                masked_webhook_url = "●●●●●●●●/webhook?token=●●●●●●●●"
            elif base_url:
                full_webhook_url = url_resolver.build("/webhook") or ""
                full_jellyfin_url = url_resolver.build("/webhook/jellyfin") or ""
                full_emby_url = url_resolver.build("/webhook/emby") or ""
                masked_webhook_url = full_webhook_url
            else:
                full_webhook_url = full_jellyfin_url = full_emby_url = ""
                masked_webhook_url = "External Server URL not configured"

        settings_header_btn = (
            '<button onclick="openSettingsModal()" class="btn-sm settings-hub-header-button" '
            'title="Configure Media Servers, Trackers, and Automation"><span>⚙️</span><span>Settings Hub</span></button>'
        )

        if member_profile:
            raw_username = member_profile
            display_username = member_profile
            status_badge = '<button onclick="openAccountModal()" class="btn-sm">My trackers</button>'
        if not is_demo and self.config.WEBHOOK_SECRET and principal:
            admin_btn += (
                '<button onclick="openAccountModal()" class="btn-sm">Accounts</button>'
                if is_admin
                else '<button onclick="openAccountModal()" class="btn-sm">My account</button>'
            )
            if principal.source == "local_account":
                admin_btn += '<button onclick="logoutDashboardAccount()" class="btn-sm">Sign out</button>'

        # Events rows & pagination metadata
        events_list = self.demo_mgr.get_demo_events() if is_demo else self.project_activity(list(self.recent_events))
        activity_filtered = not is_demo and len(events_list) != len(self.recent_events)
        if member_profile:
            events_list = [
                ev for ev in events_list if str(ev.get("user") or "").strip().lower() == member_profile.lower()
            ]
        activity_mask = self.mask_username
        if not is_admin and not is_demo:
            events_list = [
                project_dashboard_activity(ev, member=bool(member_profile), mask_username=self.mask_username)
                for ev in events_list
            ]
            activity_mask = str
        rows, events_page_info, events_page_num, events_next_disabled = (
            self.dashboard_renderer.render_activity_table_rows(
                events_list=events_list,
                is_admin=is_admin,
                is_demo=is_demo,
                cowatch_user=self.config.CO_WATCH_USER,
                is_cowatch_show_fn=self.cowatch_mgr.is_cowatch_show,
                mask_username_fn=activity_mask,
            )
        )

        webhook_html_section = self.dashboard_renderer.render_webhook_section(
            full_webhook_url=full_webhook_url,
            full_jellyfin_url=full_jellyfin_url,
            full_emby_url=full_emby_url,
            masked_webhook_url=masked_webhook_url,
            is_admin=is_admin,
        )

        clear_button_html = (
            '<button onclick="clearHistory()" class="btn-sm" style="color:#f87171;">Clear</button>'
            if is_admin
            else (
                '<button onclick="openUnlockModal()" class="btn-s'
                'm" style="color:#64748b;" title="Admin unlock re'
                'quired to clear logs">🔒 Clear</button>'
            )
        )
        manual_scrobble_btn_html = (
            (
                '<button onclick="openManualScrobbleModal()" clas'
                's="btn-sm" style="background:#2563eb;color:#fff;'
                'font-weight:600;">🔍 Manual Scrobble</button>'
            )
            if is_admin
            else (
                '<button onclick="openUnlockModal()" class="btn-s'
                'm" style="background:#1e293b;color:#94a3b8;borde'
                'r:1px solid #334155;">🔍 Manual Scrobble</button>'
            )
        )

        if is_demo:
            active_sessions = [self.demo_mgr.get_demo_playback()]
            recently_finished = None
        else:
            active_sessions = self.playback_mgr.get_active_sessions(is_admin=is_admin, profile_username=member_profile)
            recently_finished = self.playback_mgr.get_recently_finished(
                is_admin=is_admin, profile_username=member_profile
            )

        active_playback_card_html = self.dashboard_renderer.render_active_playback_card(
            active_sessions=active_sessions,
            recently_finished=recently_finished,
            is_admin=is_admin,
            movie_threshold=self.dashboard_renderer.settings.get_effective_threshold("movie"),
            episode_threshold=self.dashboard_renderer.settings.get_effective_threshold("episode"),
        )

        # Co-Watching & Multi-User configuration
        if is_demo:
            cw_user = "demo_partner"
            cw_user_display = "demo_partner"
            cw_shows = self.demo_mgr.get_demo_cowatch_shows()
            cw_devices = self.demo_mgr.get_demo_cowatch_devices()
            configured_users = self.demo_mgr.get_demo_users()
            cw_trackers = self.demo_mgr.get_demo_cowatch_trackers()["trackers"]
            household_rules = self.demo_mgr.get_demo_household_rules()
        else:
            cw_user = self.config.CO_WATCH_USER
            cw_user_display = cw_user if is_admin else "●●●●●●●●"
            cw_shows = sorted(self.cowatch_mgr.get_shows(), key=str.lower)
            cw_devices = self.cowatch_mgr.get_devices() if is_admin else []
            configured_users = self.user_mgr.list_configured_users() if is_admin else []
            cw_trackers = (
                self.user_mgr.get_user_trackers_status(cw_user) if is_admin and is_valid_named_profile(cw_user) else {}
            )
            household_rules = self.household_mgr.get_rules() if is_admin else []

        if member_profile:
            cw_user, cw_user_display = "", ""
            cw_shows, cw_devices, configured_users, household_rules = [], [], [], []
            cw_trackers = {}

        cowatch_card_html = self.dashboard_renderer.render_cowatch_card(
            cw_user=cw_user,
            cw_user_display=cw_user_display,
            cw_shows=cw_shows,
            cw_devices=cw_devices,
            configured_users=configured_users,
            cw_trackers=cw_trackers,
            sonarr_configured=self.sonarr.is_configured,
            cowatch_movies=self.config.CO_WATCH_MOVIES,
            is_admin=is_admin,
            is_demo=is_demo,
            raw_username=raw_username,
            mask_username_fn=self.mask_username,
            household_rules=household_rules,
        )

        # Two-Way Library Reconciliation Card
        if is_demo:
            sync_status = {
                "configured": True,
                "plex_configured": True,
                "plex_connected": True,
                "trakt_authenticated": True,
                "diff_count": 4,
                "interval_minutes": 0,
                "sync_on_startup": False,
                "sync_ratings": True,
            }
        elif is_admin:
            sync_status = await self.reverse_sync_mgr.get_status()
        else:
            sync_status = self.reverse_sync_mgr.get_public_status()
        bg_sync_state = (
            self.cloud_sync_mgr.get_status() if not is_demo else self.demo_mgr.get_demo_background_sync_status()
        )
        bg_interval_hours = self.settings_mgr.get_background_cloud_sync_interval_hours()

        reconcile_card_html = self.dashboard_renderer.render_reconciliation_card(
            sync_status=sync_status,
            bg_sync_state=bg_sync_state,
            bg_interval_hours=bg_interval_hours,
            is_admin=is_admin,
            repo_url=self.repo_url,
        )

        backup_card_html = self.dashboard_renderer.render_backup_card(is_admin=is_admin)

        # Personal Analytics & Statistics Hub Card
        if is_demo:
            analytics_data = self.demo_mgr.get_demo_analytics_summary()
        else:
            analytics_data = self.analytics_mgr.get_summary(
                period="all", is_admin=is_admin, profile_username=member_profile
            )
        analytics_card_html = self.dashboard_renderer.render_analytics_card(analytics_data, is_admin=is_admin)

        # Multi-Server Ecosystem Health Card
        if is_admin or is_demo:
            eco_data = await self.arr_bridge.get_ecosystem_status(
                demo=is_demo,
                plex_client=self.reverse_sync_mgr.plex,
                jellyfin_client=self.reverse_sync_mgr.jellyfin,
                emby_client=self.reverse_sync_mgr.emby,
                simkl_client=self.trackers.simkl,
                anilist_client=self.trackers.anilist,
                mal_client=self.trackers.mal,
            )
        else:
            eco_data = self.arr_bridge.get_public_ecosystem_status()
        ecosystem_card_html = self.dashboard_renderer.render_ecosystem_card(
            eco_data=eco_data,
            is_admin=is_admin,
        )

        # Multi-Tracker Architecture Hub Card & Cloud Diagnostics
        if is_demo:
            trk_status_all = self.demo_mgr.get_demo_trackers_status()
        elif is_admin:
            trk_status_all = await self.multi_tracker.get_status()
        else:
            trk_status_all = self.multi_tracker.get_public_status()

        simkl_card_html = self.dashboard_renderer.render_multi_tracker_hub_card(
            trk_status_all=trk_status_all,
            is_admin=is_admin,
            is_demo=is_demo,
            trakt_authenticated=self.trackers.trakt.is_authenticated(),
            mask_username_fn=self.mask_username,
        )
        anime_card_html = ""

        # Arr Watchlist Automation Bridge Card
        arr_status = (
            await self.arr_bridge.get_status(demo=is_demo)
            if is_admin or is_demo
            else self.arr_bridge.get_public_arr_status()
        )
        arr_bridge_card_html = self.dashboard_renderer.render_arr_bridge_card(
            arr_status=arr_status,
            is_admin=is_admin,
            repo_url=self.repo_url,
        )

        if member_profile:
            cowatch_card_html = ""
            reconcile_card_html = ""
            backup_card_html = ""
            ecosystem_card_html = ""
            arr_bridge_card_html = ""
            simkl_card_html = (
                '<section class="card" id="card-multi-tracker"><h'
                "2>My trackers</h2><p>Manage tracker connections "
                'for your profile.</p><button onclick="openAccoun'
                'tModal()" class="btn-sm">Manage my connections</'
                "button></section>"
            )
        trackers_dict = trk_status_all.get("trackers", {})
        simkl_status = trackers_dict.get("simkl", {})
        simkl_auth = simkl_status.get("authenticated", False)
        ani_status = trackers_dict.get("anilist", {})
        mal_status = trackers_dict.get("myanimelist", {})
        ani_auth = ani_status.get("authenticated", False)
        mal_auth = mal_status.get("authenticated", False)

        stats_data = self.demo_mgr.get_demo_stats() if is_demo else self.scrobble_stats
        if member_profile or activity_filtered:
            stats_data = {
                "total": analytics_data.get("total_scrobbles", 0),
                "movies": analytics_data.get("movies_watched", 0),
                "episodes": analytics_data.get("episodes_watched", 0),
                "ratings": analytics_data.get("ratings_submitted", 0),
                "collections": sum(ev.get("action") == "collection" for ev in events_list),
            }

        if is_demo:
            trakt_configured = True
            simkl_configured = True
            tmdb_configured = True
            anilist_configured = True
            mal_configured = True
            letterboxd_configured = True
        else:
            trakt_configured = bool(auth_status and self.settings_mgr.is_tracker_enabled("trakt"))
            simkl_configured = bool(simkl_auth and self.settings_mgr.is_tracker_enabled("simkl"))
            tmdb_configured = bool(
                self.trackers.tmdb.is_authenticated() and self.settings_mgr.is_tracker_enabled("tmdb")
            )
            anilist_configured = bool(ani_auth and self.settings_mgr.is_tracker_enabled("anilist"))
            mal_configured = bool(mal_auth and self.settings_mgr.is_tracker_enabled("mal"))
            letterboxd_configured = bool(
                self.trackers.letterboxd.is_configured() and self.settings_mgr.is_tracker_enabled("letterboxd")
            )

        if member_profile:
            tmdb_configured = letterboxd_configured = False
            own_trackers = self.user_mgr.get_user_trackers_status(member_profile) if member_valid else {}
            simkl_configured = bool(own_trackers.get("simkl", {}).get("authenticated"))
            anilist_configured = bool(own_trackers.get("anilist", {}).get("authenticated"))
            mal_configured = bool(own_trackers.get("mal", {}).get("authenticated"))

        cowatch_user = "" if member_profile else self.config.CO_WATCH_USER
        cowatch_disp = (cowatch_user if is_admin else self.mask_username(cowatch_user)) if cowatch_user else ""
        has_cowatch_partner = is_valid_named_profile(cowatch_user) and (
            is_demo or self.user_mgr.is_user_authenticated(cowatch_user)
        )
        incognito_header_btn = (
            '<button type="button" id="incognito-status-button" class="btn-sm" '
            'onclick="openIncognitoControls()" aria-label="Open Incognito controls">Incognito</button>'
            if (is_admin or member_profile) and not is_demo
            else ""
        )

        first_run_wizard_html = ""
        if is_admin and not is_demo:
            enabled_servers = [k for k in ("plex", "jellyfin", "emby") if self.settings_mgr.is_server_enabled(k)]
            server_ready = bool(enabled_servers)
            tracker_ready = any(v == "active" for v in self.multi_tracker.tracker_states().values())
            webhook_tested = int(stats_data.get("total", 0) or 0) > 0
            if not (server_ready and tracker_ready):
                done_count = int(server_ready) + int(tracker_ready) + int(webhook_tested)
                srv_badge = "✅ Ready" if server_ready else "Pending"
                trk_badge = "✅ Ready" if tracker_ready else "Pending"
                wh_badge = "✅ Done" if webhook_tested else "Optional"
                first_run_wizard_html = (
                    '<section class="card" id="card-first-run-wizard" aria-labelledby="first-run-wizard-title">'
                    '<div class="u-display-flex u-justify-content-space-between u-align-items-center '
                    'u-flex-wrap-wrap u-gap-8px u-margin-bottom-10px">'
                    '<div><h3 id="first-run-wizard-title" class="u-margin-0">🚀 First-Run Setup Wizard</h3>'
                    f'<p class="u-color-text-muted u-font-size-12px u-margin-0">Step {min(done_count + 1, 3)} of 3 '
                    f"({done_count}/3 complete) — pick a server, connect a tracker, and send a test webhook.</p></div>"
                    '<button type="button" class="btn-sm" onclick="dismissFirstRunWizard()">Dismiss</button>'
                    "</div>"
                    '<div class="u-display-grid u-grid-template-columns-repeat-auto-fit-minmax-130px-1fr u-gap-10px">'
                    '<div class="u-background-bg-page u-border-1px-solid-334155 '
                    'u-border-radius-8px u-padding-10px-12px">'
                    '<div class="u-font-size-12px u-font-weight-600 u-margin-bottom-6px">'
                    f"1. Media Server ({srv_badge})</div>"
                    '<div class="u-display-flex u-flex-wrap-wrap u-gap-6px">'
                    '<button type="button" class="btn-sm" onclick="enableWizardServer(\'plex\')">Plex</button>'
                    '<button type="button" class="btn-sm" onclick="enableWizardServer(\'jellyfin\')">Jellyfin</button>'
                    '<button type="button" class="btn-sm" onclick="enableWizardServer(\'emby\')">Emby</button>'
                    "</div></div>"
                    '<div class="u-background-bg-page u-border-1px-solid-334155 '
                    'u-border-radius-8px u-padding-10px-12px">'
                    '<div class="u-font-size-12px u-font-weight-600 u-margin-bottom-6px">'
                    f"2. Primary Tracker ({trk_badge})</div>"
                    '<div class="u-display-flex u-flex-wrap-wrap u-gap-6px">'
                    '<button type="button" class="btn-sm" onclick="openSettingsModal(\'trackers\')">'
                    "Open Trackers Setup</button></div></div>"
                    '<div class="u-background-bg-page u-border-1px-solid-334155 '
                    'u-border-radius-8px u-padding-10px-12px">'
                    '<div class="u-font-size-12px u-font-weight-600 u-margin-bottom-6px">'
                    f"3. Test Webhook ({wh_badge})</div>"
                    '<div class="u-display-flex u-flex-wrap-wrap u-gap-6px">'
                    '<button type="button" class="btn-sm" onclick="openTestWebhookModal()">'
                    "Send Test Webhook</button></div></div>"
                    "</div>"
                    '<div id="first-run-wizard-status" class="u-color-text-muted u-font-size-12px u-margin-top-8px" '
                    'aria-live="polite"></div>'
                    "</section>"
                )

        replacements = {
            "{{DEMO_BANNER}}": demo_banner,
            "{{DEMO_HEADER_BTN}}": demo_header_btn,
            "{{SETTINGS_HEADER_BTN}}": settings_header_btn,
            "{{DEMO_FOOTER_LINK}}": demo_footer_link,
            "{{STATUS_BADGE}}": status_badge,
            "{{ADMIN_BTN}}": admin_btn,
            "{{INCOGNITO_BTN}}": incognito_header_btn,
            "{{FIRST_RUN_WIZARD}}": first_run_wizard_html,
            "{{ACTIVE_PLAYBACK_CARD}}": active_playback_card_html,
            "{{UP_NEXT_CARD}}": (
                Path(__file__).resolve().parents[1] / "templates" / "dashboard" / "cards" / "up_next.html"
            ).read_text(encoding="utf-8"),
            "{{ACCOUNT_DISPLAY}}": (
                "@" + esc(display_username) if display_username else "Connected" if auth_status else "Not Connected"
            ),
            "{{TOKEN_HEALTH_CLASS}}": token_health_class,
            "{{TOKEN_HEALTH_STR}}": esc(token_health_str),
            "{{ALLOWED_USERS_DISPLAY}}": esc(allowed_users_display),
            "{{ALLOWED_LIBS_DISPLAY}}": esc(allowed_libs_display),
            "{{SYNC_COLLECTION_DISPLAY}}": ("On" if self.settings_mgr.is_sync_collection_enabled() else "Off"),
            "{{UPTIME_STR}}": esc(self.get_uptime_str()),
            "{{QUEUE_CLASS}}": ("pending" if pending_queue > 0 else "clear"),
            "{{PENDING_QUEUE}}": str(pending_queue),
            "{{NOTIF_SUMMARY}}": esc(notif_summary),
            "{{STAT_TOTAL}}": str(stats_data["total"]),
            "{{STAT_MOVIES}}": str(stats_data["movies"]),
            "{{STAT_EPISODES}}": str(stats_data["episodes"]),
            "{{STAT_RATINGS}}": str(stats_data["ratings"]),
            "{{STAT_COLLECTIONS}}": str(stats_data.get("collections", 0)),
            "{{WEBHOOK_CARD}}": webhook_html_section,
            "{{ECOSYSTEM_CARD}}": ecosystem_card_html,
            "{{SIMKL_CARD}}": simkl_card_html,
            "{{ANIME_CARD}}": anime_card_html,
            "{{ARR_BRIDGE_CARD}}": arr_bridge_card_html,
            "{{COWATCH_CARD}}": cowatch_card_html,
            "{{ANALYTICS_CARD}}": analytics_card_html,
            "{{RECONCILIATION_CARD}}": reconcile_card_html,
            "{{BACKUP_CARD}}": backup_card_html,
            "{{MANUAL_SCROBBLE_BTN}}": manual_scrobble_btn_html,
            "{{RETRY_QUEUE_BTN}}": (
                (
                    '<button onclick="retryQueue()" class="btn-sm" st'
                    'yle="background:#d97706;color:#fff;font-weight:6'
                    '00;">🔄 Retry Queue ('
                    f"{pending_queue}"
                    ")</button>"
                )
                if pending_queue > 0
                else ""
            ),
            "{{CLEAR_BUTTON}}": clear_button_html,
            "{{ACTIONS_HEADER}}": ('<th class="activity-actions-header">Actions</th>' if is_admin else ""),
            "{{EVENT_ROWS}}": rows,
            "{{EVENTS_PAGE_INFO}}": events_page_info,
            "{{EVENTS_PAGE_NUM}}": events_page_num,
            "{{EVENTS_NEXT_DISABLED}}": events_next_disabled,
            "{{IS_ADMIN_JS}}": ("true" if is_admin else "false"),
            "{{IS_DEMO_JS}}": ("true" if is_demo else "false"),
            "{{IS_MEMBER_JS}}": ("true" if member_profile else "false"),
            "{{ACCOUNT_USERNAME_JS}}": json.dumps(
                principal.username if principal and principal.source == "local_account" else None
            ),
            "{{APP_VERSION}}": self.APP_VERSION,
            "{{ROOT_PATH}}": esc(getattr(self.config, "ROOT_PATH", "") or ""),
            "{{REPO_URL}}": self.repo_url,
            "{{SCROBBLE_CHECKED_TRAKT}}": ("checked" if trakt_configured else ""),
            "{{SCROBBLE_CHECKED_SIMKL}}": ("checked" if simkl_configured else ""),
            "{{SCROBBLE_CHECKED_TMDB}}": ("checked" if tmdb_configured else ""),
            "{{SCROBBLE_CHECKED_ANILIST}}": ("checked" if anilist_configured else ""),
            "{{SCROBBLE_CHECKED_MAL}}": ("checked" if mal_configured else ""),
            "{{SCROBBLE_CHECKED_LETTERBOXD}}": ("checked" if letterboxd_configured else ""),
            "{{SCROBBLE_CHECKED_TRAKT_JS}}": ("true" if trakt_configured else "false"),
            "{{SCROBBLE_CHECKED_SIMKL_JS}}": ("true" if simkl_configured else "false"),
            "{{SCROBBLE_CHECKED_TMDB_JS}}": ("true" if tmdb_configured else "false"),
            "{{SCROBBLE_CHECKED_ANILIST_JS}}": ("true" if anilist_configured else "false"),
            "{{SCROBBLE_CHECKED_MAL_JS}}": ("true" if mal_configured else "false"),
            "{{SCROBBLE_CHECKED_LETTERBOXD_JS}}": ("true" if letterboxd_configured else "false"),
            "{{SCROBBLE_BADGE_TRAKT}}": (
                "" if trakt_configured else ' <span style="font-size:10px;color:#64748b;">(Not Linked)</span>'
            ),
            "{{SCROBBLE_BADGE_SIMKL}}": (
                "" if simkl_configured else ' <span style="font-size:10px;color:#64748b;">(Not Linked)</span>'
            ),
            "{{SCROBBLE_BADGE_TMDB}}": (
                "" if tmdb_configured else ' <span style="font-size:10px;color:#64748b;">(Not Configured)</span>'
            ),
            "{{SCROBBLE_BADGE_ANILIST}}": (
                "" if anilist_configured else ' <span style="font-size:10px;color:#64748b;">(Not Linked)</span>'
            ),
            "{{SCROBBLE_BADGE_MAL}}": (
                "" if mal_configured else ' <span style="font-size:10px;color:#64748b;">(Not Linked)</span>'
            ),
            "{{SCROBBLE_BADGE_LETTERBOXD}}": (
                "" if letterboxd_configured else ' <span style="font-size:10px;color:#64748b;">(Not Configured)</span>'
            ),
            "{{SCROBBLE_BADGE_COWATCH}}": (
                f' <span style="font-size:10px;color:#d8b4fe;">(@{esc(cowatch_disp)})</span>'
                if has_cowatch_partner
                else ' <span style="font-size:10px;color:#64748b;">(No partner linked)</span>'
            ),
        }
        return DashboardViewData(
            is_admin=is_admin,
            is_demo=is_demo,
            member_profile=member_profile,
            pending_queue=pending_queue,
            stats=DashboardStats(
                total=stats_data["total"],
                movies=stats_data["movies"],
                episodes=stats_data["episodes"],
                ratings=stats_data["ratings"],
                collections=stats_data.get("collections", 0),
            ),
            activity=DashboardActivityView(rows, events_page_info, events_page_num, events_next_disabled),
            cards=DashboardCards(
                playback=active_playback_card_html,
                webhooks=webhook_html_section,
                ecosystem=ecosystem_card_html,
                trackers=simkl_card_html,
                acquisition=arr_bridge_card_html,
                household=cowatch_card_html,
                analytics=analytics_card_html,
                reconciliation=reconcile_card_html,
                backup=backup_card_html,
            ),
            replacements=replacements,
        )
