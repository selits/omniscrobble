"""Activity feed table rows and status/tracker badge renderers."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from app.services.dashboard_cards.html_utils import esc, url_quote

_ACTION_MAP: dict[str, str] = {
    "scrobble_start": "play",
    "scrobble_pause": "pause",
    "scrobble_resume": "resume",
    "scrobble_stop": "scrobble",
    "mark_watched": "scrobble",
    "manual_scrobble": "manual",
    "manual_start": "manual play",
    "playback_stopped": "stop",
    "test_webhook": "test",
    "none": "ignored",
}

_TRACKER_LABELS: dict[str, str] = {
    "trakt": "TRK",
    "simkl": "SKL",
    "anilist": "ANL",
    "mal": "MAL",
    "myanimelist": "MAL",
    "tmdb": "TMDB",
    "letterboxd": "LBD",
}

_TRACKER_STATES: dict[str, tuple[str, str, str]] = {
    "success": ("✓", "Delivered", "success"),
    "queued": ("⌛", "Queued for retry", "queued"),
    "deferred": ("⌛", "Deferred pending verification", "queued"),
    "failed": ("×", "Delivery failed", "failed"),
    "skipped": ("—", "Not applicable to this event", "skipped"),
}


def format_action_label(raw_action: str) -> str:
    """Map internal webhook scrobble action names to human-readable UI labels."""
    clean = str(raw_action or "").strip()
    return _ACTION_MAP.get(clean, clean)


def should_display_cowatch_badge(action: str, result_status: str, progress: str) -> bool:
    """Determine whether an activity row qualifies for a Co-Watched status badge."""
    act = str(action or "").lower().strip()
    status = str(result_status or "").lower().strip()
    prog = str(progress or "").strip()
    if status in ("ignored", "error") or prog == "0.0%":
        return False
    return act.startswith(("mark_watched", "scrobble_stop", "test_webhook")) or act in ("scrobble", "watched")


def render_status_badge(
    action: str,
    result_status: str,
    progress: str = "",
    cowatch_status: Mapping[str, Any] | None = None,
) -> str:
    """Render an HTML status badge for scrobble actions and partner co-watch syncs."""
    raw_act = str(action or "").lower().strip()
    clean_act = format_action_label(raw_act).lower()
    stat = str(result_status or "").lower().strip()
    cw = cowatch_status or {}

    if cw.get("synced") and should_display_cowatch_badge(action, result_status, progress):
        target_txt = esc(f"@{cw['target']}" if cw.get("target") else "partner")
        reason_txt = esc(cw.get("reason") or "Shared show whitelist match")
        return (
            '<span class="activity-status-badge activity-status-cowatch" '
            f'title="Synced to {target_txt}: {reason_txt}">👥 Co-Watched</span>'
        )

    if stat in ("ok", "success", "200", "201"):
        label = "✓ OK"
        tooltip = "Action successful"
        if clean_act in ("scrobble", "manual") or raw_act.startswith(
            ("mark_watched", "scrobble_stop", "manual_scrobble")
        ):
            label = "✓ Scrobbled"
            if cw.get("reason"):
                tooltip = f"Scrobbled (Solo: {esc(cw.get('reason'))})"
            else:
                tooltip = "Scrobbled to connected trackers"
        elif clean_act == "collection" or raw_act == "collection":
            label = "✓ Added"
            tooltip = "Added to collection"
        elif clean_act == "rate" or raw_act.startswith("rate"):
            label = "✓ Rated"
            tooltip = "Rating synchronized"
        return f'<span class="activity-status-badge activity-status-success" title="{tooltip}">{label}</span>'

    if stat == "ignored":
        return (
            '<span class="activity-status-badge activity-status-ignored" '
            'title="Playback or event skipped">Ignored</span>'
        )

    if stat == "queued":
        return (
            '<span class="activity-status-badge activity-status-queued" '
            'title="Saved to offline retry queue">⏳ Queued</span>'
        )

    if stat == "deferred":
        return (
            '<span class="activity-status-badge activity-status-queued" '
            'title="Completion deferred pending verified progress">⏳ Deferred</span>'
        )

    if stat in ("error", "failed", "429") or (len(stat) == 3 and stat.isdigit() and stat[0] in ("4", "5")):
        return '<span class="activity-status-badge activity-status-failed" title="Action failed">✕ Failed</span>'

    return f'<span class="activity-status-badge activity-status-unknown">{esc(result_status)}</span>'


def render_tracker_delivery_badges(delivery: Mapping[str, Any] | None) -> str:
    """Render compact, data-backed upstream tracker delivery states."""
    badges: list[str] = []
    for tracker, status in (delivery or {}).items():
        key = str(tracker).lower()
        state = _TRACKER_STATES.get(str(status).lower())
        if key not in _TRACKER_LABELS or not state:
            continue
        icon, description, state_class = state
        if key == "letterboxd" and state_class == "success":
            description = "Saved to local Letterboxd CSV diary"
        title = esc(f"{_TRACKER_LABELS[key]}: {description}")
        badges.append(
            f'<span class="tracker-delivery-badge tracker-delivery-{state_class}" '
            f'title="{title}" aria-label="{title}">{_TRACKER_LABELS[key]} {icon}</span>'
        )
    if not badges:
        return ""
    return f'<span class="tracker-delivery-badges" aria-label="Tracker delivery">{"".join(badges)}</span>'


def render_activity_table_rows(
    events_list: Sequence[Mapping[str, Any]],
    *,
    is_admin: bool,
    is_demo: bool,
    cowatch_user: str,
    is_cowatch_show_fn: Callable[[str | None], bool],
    mask_username_fn: Callable[[str | None], str],
) -> tuple[str, str, str, str]:
    """Render recent activity table rows and pagination metadata."""
    total_events = len(events_list)
    initial_page_size = 10
    total_pages = max(1, (total_events + initial_page_size - 1) // initial_page_size) if total_events > 0 else 1
    events_page_info = (
        f"Showing 1–{min(initial_page_size, total_events)} of {total_events} events" if total_events > 0 else "0 events"
    )
    events_page_num = f"Page 1 of {total_pages}"
    events_next_disabled = "" if total_pages > 1 else "disabled"

    ssr_events = events_list[:initial_page_size]
    col_span = 7 if is_admin else 6
    if not ssr_events:
        empty_row = (
            f'<tr><td colspan="{col_span}" class="activity-empty">'
            "No scrobble events received yet. Start playing media on Plex, Jellyfin, or Emby to test!"
            "</td></tr>"
        )
        return empty_row, events_page_info, events_page_num, events_next_disabled

    row_chunks: list[str] = []
    for ev in ssr_events:
        raw_user = str(ev.get("user", ""))
        u = raw_user if is_admin else mask_username_fn(raw_user)
        server_raw = str(ev.get("server", "plex")).lower()
        server_name = server_raw.title() if server_raw in {"jellyfin", "emby", "tautulli"} else "Plex"
        badge_cls = "plex" if server_raw == "tautulli" else server_name.lower()
        server_badge = f'<span class="activity-server-badge activity-server-{badge_cls}">{server_name}</span>'

        action_col = ""
        if is_admin:
            media_payload = ev.get("media_payload")
            show_title = ev.get("show_title") or (ev.get("title") if ev.get("type") == "show" else None)
            if not show_title and isinstance(media_payload, Mapping) and media_payload.get("media_type") == "show":
                show_title = media_payload.get("title")

            action_buttons: list[str] = []
            ev_type = str(ev.get("type", "")).lower()
            media_kind = (
                "series" if ev_type in {"show", "series", "episode"} else ("movie" if ev_type == "movie" else "")
            )
            media_title = ev.get("show_title") or ev.get("title")
            if media_kind and media_title:
                kind_esc = url_quote(media_kind)
                title_esc = url_quote(media_title)
                action_buttons.append(
                    f'<button data-kind="{kind_esc}" data-term="{title_esc}" '
                    'onclick="openAddArrModal(decodeURIComponent(this.dataset.kind), '
                    'decodeURIComponent(this.dataset.term))" '
                    'class="btn-sm activity-row-button activity-row-button-arr" '
                    'title="Search and add this title in Sonarr or Radarr">+ Add *Arr</button>'
                )
            if show_title:
                show_str = str(show_title)
                show_esc = url_quote(show_str)
                if not is_cowatch_show_fn(show_str):
                    action_buttons.append(
                        f'<button data-show="{show_esc}" '
                        'onclick="quickAddShow(decodeURIComponent(this.dataset.show), this)" '
                        'class="btn-sm activity-row-button activity-row-button-cowatch" '
                        'title="Add show to co-watch whitelist">+ Co-Watch</button>'
                    )
            if (cowatch_user or is_demo) and media_payload:
                media_enc = url_quote(json.dumps(media_payload))
                raw_act = str(ev.get("action", "")).lower().strip()
                res_stat = str(ev.get("result_status", "")).lower().strip()
                prog_val = str(ev.get("progress", "")).strip()
                is_completion = raw_act.startswith(("mark_watched", "scrobble_stop", "collection", "rate")) or (
                    raw_act in ("scrobble", "watched")
                )
                if is_completion and res_stat != "ignored" and prog_val != "0.0%":
                    cw = ev.get("cowatch_status") or {}
                    if not cw.get("synced"):
                        action_buttons.append(
                            f"<button onclick=\"quickSyncPartner('{media_enc}', this)\" "
                            'class="btn-sm activity-row-button activity-row-button-partner" '
                            'title="Manually push this watch event to partner account">+ Sync Partner</button>'
                        )
                    if raw_act.startswith(("mark_watched", "scrobble_stop")) or raw_act in ("scrobble", "watched"):
                        action_buttons.append(
                            f"<button onclick=\"quickUnscrobble('{media_enc}', this)\" "
                            'class="btn-sm activity-row-button activity-row-button-danger" '
                            'title="Unscrobble / Remove from connected trackers">🗑️ Unscrobble</button>'
                        )
            action_col = (
                f'<td class="activity-actions-cell">'
                f'<div class="activity-row-actions">{"".join(action_buttons)}</div></td>'
            )

        status_badge_html = render_status_badge(
            str(ev.get("action", "")),
            str(ev.get("result_status", "")),
            str(ev.get("progress", "")),
            ev.get("cowatch_status"),
        )
        tracker_badges_html = render_tracker_delivery_badges(ev.get("tracker_delivery"))

        title_disp = esc(ev.get("title", ""))
        type_disp = esc(ev.get("type", ""))
        user_disp = esc(u)
        action_raw = str(ev.get("action", ""))
        progress_raw = str(ev.get("progress", "")).strip()
        clean_action = format_action_label(action_raw)
        action_disp = esc(clean_action)
        progress_disp = esc(progress_raw)
        if (
            progress_disp
            and progress_raw not in clean_action
            and "(" not in clean_action
            and clean_action.lower() not in ("collection", "ignored")
        ):
            action_text = f"{action_disp} ({progress_disp})"
        else:
            action_text = action_disp
        time_disp = esc(ev.get("timestamp", ""))

        row_html = (
            '<tr class="activity-row">'
            f'<td class="activity-time">{time_disp}</td>'
            f'<td class="activity-title">{title_disp}</td>'
            f'<td><span class="activity-type">{type_disp}</span></td>'
            f'<td class="activity-user"><div class="activity-user-content">'
            f"{server_badge}<span>{user_disp}</span></div></td>"
            f'<td><span class="activity-action">{action_text}</span></td>'
            f'<td><div class="activity-status-group">{status_badge_html}{tracker_badges_html}</div></td>'
            f"{action_col}"
            "</tr>"
        )
        row_chunks.append(row_html + "\n")

    return "".join(row_chunks), events_page_info, events_page_num, events_next_disabled
