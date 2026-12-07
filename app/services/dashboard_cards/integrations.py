"""Ecosystem health, Multi-Tracker Hub, and *Arr Content Bridge card renderers."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from app.services.dashboard_cards.html_utils import esc, render_card_template, safe_http_url
from app.services.dashboard_cards.models import (
    ArrBridgeCardView,
    EcosystemCardView,
    MultiTrackerHubView,
    TrackerHubItemView,
)

_ECOSYSTEM_ICONS: dict[str, str] = {
    "plex": "🔶",
    "jellyfin": "🟣",
    "emby": "🟢",
    "trakt": "🔴",
    "simkl": "✨",
    "anilist": "⚡",
    "myanimelist": "🎌",
    "sonarr": "📺",
    "radarr": "🍿",
}

TRACKER_HUB_CATALOG: tuple[tuple[str, str, str, str, str], ...] = (
    ("trakt", "universal", "🔴", "Trakt.tv", "Universal &bull; Movies &amp; Shows"),
    ("simkl", "universal", "🔵", "Simkl", "Universal &bull; Movies, Shows, Anime"),
    ("tmdb", "universal", "🟡", "TMDb", "Universal &bull; Watchlist &amp; Ratings"),
    ("anilist", "anime", "🔷", "AniList", "Anime &bull; Episodes &amp; Ratings"),
    ("myanimelist", "anime", "🟦", "MyAnimeList", "Anime &bull; Episodes &amp; Ratings"),
    ("kitsu", "anime", "🟠", "Kitsu", "Anime &bull; Progress &amp; Ratings"),
    ("letterboxd", "social_diary", "🟢", "Letterboxd", "Social Diary &bull; Film Diary &amp; CSV"),
    ("serializd", "social_diary", "🟨", "Serializd", "Social Diary &bull; TV Episode Diary"),
    ("mdblist", "lists_ratings", "🟣", "MDBList", "Lists &amp; Ratings &bull; Score Aggregation"),
)


def build_multi_tracker_hub_view(
    trk_status_all: Mapping[str, Any],
    *,
    is_admin: bool,
    is_demo: bool,
    trakt_authenticated: bool,
    anime_auto_detect: bool,
    is_tracker_enabled_fn: Callable[[str], bool],
    mask_username_fn: Callable[[str | None], str],
) -> MultiTrackerHubView:
    """Build a typed MultiTrackerHubView from raw tracker status payloads."""
    raw_trackers = trk_status_all.get("trackers")
    trackers_dict: Mapping[str, Any] = raw_trackers if isinstance(raw_trackers, Mapping) else {}
    simkl_raw = trackers_dict.get("simkl")
    simkl_auth = bool(simkl_raw.get("authenticated", False)) if isinstance(simkl_raw, Mapping) else False

    items: list[TrackerHubItemView] = []
    for trk_id, category, icon, name, desc_html in TRACKER_HUB_CATALOG:
        t_raw = trackers_dict.get(trk_id)
        t_info: Mapping[str, Any] = t_raw if isinstance(t_raw, Mapping) else {}
        t_auth = bool(t_info.get("authenticated", False))
        t_cfg = bool(t_info.get("configured", False))
        t_user = t_info.get("user")
        t_user_str = str(t_user) if t_user else None
        t_disp_user = (t_user_str if is_admin else mask_username_fn(t_user_str)) if t_user_str else None
        items.append(
            TrackerHubItemView(
                id=trk_id,
                category=category,
                icon=icon,
                name=name,
                description_html=desc_html,
                authenticated=t_auth,
                configured=t_cfg,
                enabled=bool(is_tracker_enabled_fn(trk_id)),
                display_user=t_disp_user,
            )
        )

    return MultiTrackerHubView(
        items=tuple(items),
        simkl_authenticated=simkl_auth,
        trakt_authenticated=trakt_authenticated,
        anime_auto_detect=anime_auto_detect,
        is_admin=is_admin,
        is_demo=is_demo,
    )


def render_ecosystem_card(view: EcosystemCardView) -> str:
    """Render multi-server ecosystem health topology card."""
    card_parts: list[str] = []
    for srv in view.servers:
        srv_icon = _ECOSYSTEM_ICONS.get(srv.id, "🎬")
        srv_name = esc(srv.name)
        is_disabled = (not srv.enabled) or srv.status == "disabled" or srv.badge in ("Disabled", "Paused")
        card_class = "eco-card eco-card-disabled" if is_disabled else "eco-card"
        status_class = (
            "disabled"
            if is_disabled
            else (srv.status if srv.status in {"connected", "available", "error"} else "unknown")
        )

        toggle_btn = ""
        if view.is_admin and srv.id in ("plex", "jellyfin", "emby"):
            config_gear = (
                f"<button onclick=\"openReconcileSettingsModal('{srv.id}')\" "
                f'class="btn-sm eco-config-button" title="Configure {srv_name} Direct API">⚙️</button>'
            )
            if srv.enabled:
                toggle_btn = (
                    f"{config_gear} <button onclick=\"toggleSetting('server', '{srv.id}', false, this)\" "
                    f'class="btn-sm eco-control-button" title="Disable {srv_name}">'
                    "<span>⏸</span><span>Disable</span></button>"
                )
            else:
                toggle_btn = (
                    f"{config_gear} <button onclick=\"toggleSetting('server', '{srv.id}', true, this)\" "
                    f'class="btn-sm eco-control-button eco-control-enable" title="Enable {srv_name}">'
                    "<span>▶</span><span>Enable</span></button>"
                )

        details_esc = esc(srv.details)
        card_parts.append(
            f'<div class="{card_class}">'
            '<div class="eco-card-heading"><div class="eco-card-title-group">'
            f'<span class="eco-card-icon">{srv_icon}</span>'
            '<div class="eco-card-name-group">'
            f'<div class="eco-card-name">{srv_name}</div>'
            f'<div class="eco-card-category">{esc(srv.category)}</div>'
            "</div></div>"
            f'<span class="eco-status-badge is-{status_class}">{esc(srv.badge)}</span>'
            "</div>"
            '<div class="eco-card-footer">'
            f'<div class="eco-card-details" title="{details_esc}">{details_esc}</div>'
            f"{toggle_btn}</div></div>"
        )

    return render_card_template(
        "ecosystem.html",
        {
            "{{HEALTHY_COUNT}}": str(view.healthy_count),
            "{{TOTAL_COUNT}}": str(view.total_count),
            "{{ECO_CARDS_HTML}}": "".join(card_parts),
        },
    )


def render_multi_tracker_hub_card(view: MultiTrackerHubView) -> str:
    """Render unified Multi-Tracker Architecture Hub card with 9 cloud tracker cards."""
    if view.is_admin:
        quick_scrobble_btn = (
            '<button onclick="openManualScrobbleModal()" '
            'class="btn-sm u-background-accent-color u-color-fff u-font-weight-600 '
            "u-padding-6px-12px u-font-size-12px u-cursor-pointer u-display-inline-flex "
            'u-align-items-center u-gap-4px u-white-space-nowrap">🍿 Quick Scrobble</button>'
        )
    else:
        quick_scrobble_btn = (
            '<button onclick="openUnlockModal()" '
            'class="btn-sm u-background-bg-surface u-border-1px-solid-334155 '
            "u-color-text-muted u-padding-6px-12px u-font-size-12px u-cursor-pointer "
            'u-white-space-nowrap">🔒 Quick Scrobble</button>'
        )

    cross_sync_ready = view.simkl_authenticated and (view.is_demo or view.trakt_authenticated)
    cross_sync_btn = ""
    if cross_sync_ready:
        if view.is_admin:
            cross_sync_btn = (
                '<button onclick="openCrossSyncModal(true)" '
                'class="btn-sm u-background-accent-color u-color-fff u-font-weight-600 '
                "u-padding-6px-12px u-font-size-12px u-cursor-pointer u-display-inline-flex "
                'u-align-items-center u-gap-4px u-white-space-nowrap">🔄 Reconcile Trakt & Simkl</button>'
            )
        else:
            cross_sync_btn = (
                '<button onclick="openUnlockModal()" '
                'class="btn-sm u-background-bg-surface u-border-1px-solid-334155 '
                "u-color-text-muted u-padding-6px-12px u-font-size-12px u-cursor-pointer "
                'u-white-space-nowrap">🔒 Reconcile</button>'
            )

    active_trackers_count = 0
    hub_items: list[str] = []
    for item in view.items:
        if not item.enabled and (item.authenticated or item.configured):
            t_badge = (
                '<span class="u-background-bg-surface u-border-1px-solid-475569 '
                "u-color-text-muted u-padding-2px-8px u-border-radius-4px "
                'u-font-size-11px u-font-weight-600">⏸ Paused</span>'
            )
        elif item.authenticated:
            active_trackers_count += 1
            u_suffix = f" (@{esc(item.display_user)})" if item.display_user else ""
            t_badge = (
                '<span class="u-background-064e3b u-border-1px-solid-059669 '
                "u-color-a7f3d0 u-padding-2px-8px u-border-radius-4px "
                f'u-font-size-11px u-font-weight-600">● Active{u_suffix}</span>'
            )
        elif item.configured:
            active_trackers_count += 1
            t_badge = (
                '<span class="u-background-bg-surface u-border-1px-solid-eab308 '
                "u-color-fde047 u-padding-2px-8px u-border-radius-4px "
                'u-font-size-11px u-font-weight-600">● Ready</span>'
            )
        else:
            t_badge = (
                '<span class="u-background-bg-surface u-border-1px-solid-334155 '
                'u-color-text-muted u-padding-2px-8px u-border-radius-4px u-font-size-11px">● Optional</span>'
            )

        tm_id = esc(item.id)
        tm_name = esc(item.name)
        cfg_btn = (
            f"<button onclick=\"openSettingsModal('trackers', '{tm_id}')\" "
            f'class="btn-sm tracker-config-button tracker-config-{tm_id} '
            "u-background-bg-surface u-border-1px-solid-475569 u-padding-2px-7px "
            f'u-font-size-11px u-border-radius-4px u-cursor-pointer" title="{tm_name} Settings">⚙️</button>'
        )

        hub_items.append(
            '<div class="hub-tracker-item u-display-flex u-align-items-center '
            "u-justify-content-space-between u-background-bg-page u-border-1px-solid-334155 "
            f'u-border-radius-8px u-padding-10px-14px u-gap-8px" data-cat="{esc(item.category)}">'
            '<div class="u-display-flex u-align-items-center u-gap-10px u-min-width-0">'
            f'<span class="u-font-size-18px u-flex-shrink-0">{item.icon}</span>'
            '<div class="u-min-width-0">'
            '<div class="u-font-size-13px u-font-weight-600 u-color-text-main '
            f'u-white-space-nowrap u-overflow-hidden u-text-overflow-ellipsis">{tm_name}</div>'
            f'<div class="u-font-size-11px u-color-text-muted">{item.description_html}</div>'
            "</div></div>"
            '<div class="u-display-flex u-align-items-center u-gap-6px u-flex-shrink-0">'
            f"{t_badge}{cfg_btn}</div></div>"
        )

    return render_card_template(
        "multi_tracker_hub.html",
        {
            "{{ACTIVE_COUNT}}": str(active_trackers_count),
            "{{HUB_ITEMS_HTML}}": "".join(hub_items),
            "{{ANIME_ENGINE_LABEL}}": "Auto-Detect Active" if view.anime_auto_detect else "Explicit Only",
            "{{CROSS_SYNC_LABEL}}": "Ready" if cross_sync_ready else "Requires Trakt + Simkl Auth",
            "{{QUICK_SCROBBLE_BTN}}": quick_scrobble_btn,
            "{{CROSS_SYNC_BTN}}": cross_sync_btn,
        },
    )


def render_arr_bridge_card(view: ArrBridgeCardView) -> str:
    """Render Content Bridge & *Arr Watchlist Automation card."""
    search_label = "Enabled" if view.search_on_add else "Disabled"
    alerts_label = "On" if view.notify_on_add else "Off"
    acquisition_summary = (
        '<span class="u-font-size-12px u-color-text-muted">Search on add: '
        f"<strong>{search_label}</strong> &bull; Alerts: <strong>{alerts_label}</strong></span>"
    )

    if view.configured:
        poll_text = f"Polling: Every {view.interval_minutes}m" if view.interval_minutes > 0 else "Polling: Manual"
        auto_badge = (
            '<span class="u-background-bg-page u-border-1px-solid-334155 '
            f'u-color-text-muted u-padding-2px-8px u-border-radius-4px u-font-size-11px">{poll_text}</span>'
        )

        sonarr_desc = "Online" if view.sonarr_connected else "Unreachable"
        radarr_desc = "Online" if view.radarr_connected else "Unreachable"
        overseerr_desc = "Online" if view.overseerr_connected else "Unreachable"
        overseerr_app_esc = esc(view.overseerr_app_name)

        overseerr_pill = (
            '<span class="u-background-bg-page u-border-1px-solid-334155 u-color-text-main '
            "u-padding-3px-9px u-border-radius-6px u-font-size-12px u-display-inline-flex "
            f'u-align-items-center u-gap-6px"><span class="u-color-a855f7">✨ {overseerr_app_esc}</span>'
            f'<span class="u-color-10b981 u-font-weight-600">{overseerr_desc}</span></span>'
            if view.overseerr_configured
            else (
                '<span class="u-background-bg-page u-border-1px-solid-334155 u-color-text-muted '
                'u-padding-3px-9px u-border-radius-6px u-font-size-12px">✨ Overseerr: Off</span>'
            )
        )

        sonarr_pill = (
            '<span class="u-background-bg-page u-border-1px-solid-334155 u-color-text-main '
            "u-padding-3px-9px u-border-radius-6px u-font-size-12px u-display-inline-flex "
            'u-align-items-center u-gap-6px"><span class="u-color-accent-color">📺 Sonarr</span>'
            f'<span class="u-color-10b981 u-font-weight-600">{sonarr_desc}</span></span>'
            if view.sonarr_configured
            else (
                '<span class="u-background-bg-page u-border-1px-solid-334155 u-color-text-muted '
                'u-padding-3px-9px u-border-radius-6px u-font-size-12px">📺 Sonarr: Off</span>'
            )
        )

        radarr_pill = (
            '<span class="u-background-bg-page u-border-1px-solid-334155 u-color-text-main '
            "u-padding-3px-9px u-border-radius-6px u-font-size-12px u-display-inline-flex "
            'u-align-items-center u-gap-6px"><span class="u-color-f59e0b">🍿 Radarr</span>'
            f'<span class="u-color-10b981 u-font-weight-600">{radarr_desc}</span></span>'
            if view.radarr_configured
            else (
                '<span class="u-background-bg-page u-border-1px-solid-334155 u-color-text-muted '
                'u-padding-3px-9px u-border-radius-6px u-font-size-12px">🍿 Radarr: Off</span>'
            )
        )

        sync_btn_html = (
            '<button onclick="triggerArrWatchlistSync(this)" '
            'class="btn-sm u-background-10b981 u-color-fff u-font-weight-600 '
            'u-display-inline-flex u-align-items-center u-gap-6px u-padding-8px-14px">⚡ Sync Watchlist Now</button>'
            if view.is_admin
            else (
                '<button onclick="openUnlockModal()" '
                'class="btn-sm u-background-bg-surface u-border-1px-solid-334155 '
                "u-color-text-muted u-display-inline-flex u-align-items-center u-gap-6px "
                'u-padding-8px-14px">🔒 Sync Watchlist</button>'
            )
        )
        add_media_btn_html = (
            '<button onclick="openAddArrModal()" '
            'class="btn-sm u-background-0369a1 u-color-fff u-font-weight-600 '
            'u-display-inline-flex u-align-items-center u-gap-6px u-padding-8px-14px">➕ Add Media</button>'
            if view.is_admin
            else (
                '<button onclick="openUnlockModal()" '
                'class="btn-sm u-background-bg-surface u-border-1px-solid-334155 '
                'u-color-text-muted u-padding-8px-14px">🔒 Add Media</button>'
            )
        )

        return render_card_template(
            "arr_bridge_configured.html",
            {
                "{{AUTO_BADGE}}": auto_badge,
                "{{OVERSEERR_PILL}}": overseerr_pill,
                "{{SONARR_PILL}}": sonarr_pill,
                "{{RADARR_PILL}}": radarr_pill,
                "{{ACQUISITION_SUMMARY}}": acquisition_summary,
                "{{ADD_MEDIA_BTN}}": add_media_btn_html,
                "{{SYNC_BTN}}": sync_btn_html,
            },
        )

    return render_card_template(
        "arr_bridge_unconfigured.html",
        {"{{REPO_URL}}": safe_http_url(view.repo_url, default="https://github.com/selits/omniscrobble")},
    )
