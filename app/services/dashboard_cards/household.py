"""Watch Together & Household Multi-Tenancy card renderer."""

from __future__ import annotations

from collections.abc import Callable

from app.services.dashboard_cards.html_utils import esc, render_card_template, url_quote
from app.services.dashboard_cards.models import CowatchCardView


def render_cowatch_card(
    view: CowatchCardView,
    *,
    mask_username_fn: Callable[[str | None], str],
) -> str:
    """Render Watch Together & Multi-User Accounts management card."""
    is_admin = view.is_admin

    if not is_admin:
        count = len(view.cw_shows)
        plural = "s" if count != 1 else ""
        chips_html = (
            f'<div class="cowatch-privacy-hint"><span>🔒</span><span>'
            f"<strong>{count} shared show{plural} configured</strong> &bull; "
            "Unlock admin access to view titles and manage whitelist.</span></div>"
        )
    else:
        chip_parts: list[str] = []
        for s in view.cw_shows:
            s_enc = url_quote(s)
            s_esc = esc(s)
            del_btn = (
                f'<button data-show="{s_enc}" '
                'onclick="removeCowatchShow(decodeURIComponent(this.dataset.show))" '
                f'title="Remove {s_esc}" class="cowatch-chip-del">&times;</button>'
            )
            chip_parts.append(f'<span class="cowatch-chip" data-title="{esc(s.lower())}">{s_esc}{del_btn}</span>')
        chips_html = (
            "".join(chip_parts)
            if chip_parts
            else (
                '<span class="cowatch-empty">No shows added yet. '
                "Add shows below or directly from recent activity.</span>"
            )
        )

    if not is_admin:
        device_chips_html = (
            '<div class="cowatch-privacy-hint"><span>🔒</span>'
            "<span>Unlock admin access to manage allowed devices.</span></div>"
        )
        devices_count_badge = "🔒"
    else:
        devices_count_badge = str(len(view.cw_devices)) if view.cw_devices else "All"
        if not view.cw_devices:
            device_chips_html = (
                '<span class="cowatch-empty">All devices allowed (no device filtering). '
                "Playback on any player triggers co-watch.</span>"
            )
        else:
            dev_parts: list[str] = []
            for d in view.cw_devices:
                d_enc = url_quote(d)
                d_esc = esc(d)
                del_btn = (
                    f'<button data-device="{d_enc}" '
                    'onclick="removeCowatchDevice(decodeURIComponent(this.dataset.device))" '
                    f'title="Remove {d_esc}" class="cowatch-chip-del">&times;</button>'
                )
                dev_parts.append(
                    f'<span class="cowatch-device-chip" data-title="{esc(d.lower())}">📺 {d_esc}{del_btn}</span>'
                )
            device_chips_html = "".join(dev_parts)

    if is_admin:
        device_form_html = (
            '<form onsubmit="event.preventDefault();addCowatchDevice();" '
            'autocomplete="off" class="cowatch-device-form">'
            '<div class="cowatch-form-row">'
            '<input type="text" id="cowatch-device-input" name="cowatch_device" '
            'placeholder="Add device (e.g. Apple TV, Shield TV)..." '
            'class="cowatch-form-input" autocomplete="off" />'
            '<button type="submit" class="btn-sm cowatch-add-button">+ Add Device</button>'
            "</div></form>"
            '<div class="cowatch-form-help">'
            "Leave empty to allow all devices. When configured, "
            "co-watching only dual-scrobbles on these players."
            "</div>"
        )
    else:
        device_form_html = '<div class="cowatch-admin-hint">Admin access required to configure allowed devices.</div>'

    user_rows: list[str] = []
    for u in view.configured_users:
        if not u.authenticated:
            status_class = "disconnected"
            status_text = "Not Linked"
        elif u.needs_reauth or u.auth_state in ("expired", "reauth_required"):
            status_class = "disconnected"
            status_text = "Reauth Required" if u.auth_state == "reauth_required" else "Expired"
        else:
            status_class = "connected"
            status_text = "Connected"
        link_url = f"{{{{ROOT_PATH}}}}/auth?user={url_quote(u.username)}" if not u.is_default else "{{ROOT_PATH}}/auth"

        link_btn = ""
        if is_admin:
            if not u.authenticated:
                link_btn = f'<a href="{link_url}" class="btn-sm cowatch-link-button">Link &rarr;</a>'
            elif u.needs_reauth or u.auth_state in ("expired", "reauth_required"):
                link_btn = f'<a href="{link_url}" class="btn-sm cowatch-link-button">Reauthorize &rarr;</a>'
            else:
                link_btn = f'<a href="{link_url}" class="btn-sm cowatch-reconnect-button">Reconnect</a>'

        role_label = ""
        if u.is_default:
            role_label = '<span class="cowatch-role-badge cowatch-role-default">Default</span>'
        elif u.is_cowatch_target:
            role_label = '<span class="cowatch-role-badge cowatch-role-partner">Partner</span>'

        if u.is_default and view.raw_username:
            display_name = view.raw_username if is_admin else mask_username_fn(view.raw_username)
        elif u.is_cowatch_target and not is_admin:
            display_name = "●●●●●●●●"
        else:
            display_name = u.username if is_admin else mask_username_fn(u.username)

        user_rows.append(
            '<div class="cowatch-account-row">'
            '<div class="cowatch-account-info">'
            f'<span class="cowatch-account-name">@{esc(display_name)}</span>'
            f"{role_label}</div>"
            '<div class="cowatch-account-status">'
            f'<span class="cowatch-account-connection is-{status_class}">● {status_text}</span>'
            f"{link_btn}</div></div>"
        )

    rule_movies_str = "Enabled" if view.cowatch_movies else "Disabled"
    sonarr_status_note = (
        '<span class="cowatch-sonarr-status is-connected">✓ Connected to Sonarr (type to search library)</span>'
        if view.sonarr_configured
        else (
            '<span class="cowatch-sonarr-status">'
            "Configure SONARR_URL & SONARR_API_KEY in .env for library search</span>"
        )
    )

    cw_user_display_esc = esc(view.cw_user_display)
    partner_trackers_html = ""
    if view.cw_user:
        cw_user_enc = url_quote(view.cw_user)
        tracker_badges: list[str] = []
        tracker_labels = (
            ("trakt", "Trakt"),
            ("simkl", "Simkl"),
            ("anilist", "AniList"),
            ("mal", "MyAnimeList"),
        )
        for trk_key, trk_name in tracker_labels if is_admin else ():
            info = view.cw_trackers.get(trk_key, {})
            auth = bool(info.get("authenticated", False))
            reauth_needed = bool(info.get("needs_reauth")) or info.get("auth_state") in ("expired", "reauth_required")
            if not auth:
                badge_class = "disconnected"
                status_txt = "Not Linked"
            elif reauth_needed:
                badge_class = "disconnected"
                status_txt = "Reauth Required" if info.get("auth_state") == "reauth_required" else "Expired"
            else:
                badge_class = "connected"
                status_txt = "Connected"

            act_btn = ""
            if is_admin:
                if trk_key == "trakt":
                    link_href = f"/auth?user={cw_user_enc}"
                    btn_label = "Reconnect" if auth else "Link &rarr;"
                    act_btn = f'<a href="{link_href}" class="btn-sm cowatch-tracker-action">{btn_label}</a>'
                elif trk_key == "simkl":
                    btn_label = "PIN Reconnect" if auth else "Link PIN"
                    act_btn = (
                        f'<button data-user="{cw_user_enc}" '
                        'onclick="openSimklModal(decodeURIComponent(this.dataset.user))" '
                        f'class="btn-sm cowatch-tracker-action tracker-simkl">{btn_label}</button>'
                    )
                elif trk_key == "anilist":
                    btn_label = "Token" if auth else "Link &rarr;"
                    act_btn = (
                        f'<button data-user="{cw_user_enc}" '
                        'onclick="openAnilistModal(decodeURIComponent(this.dataset.user))" '
                        f'class="btn-sm cowatch-tracker-action tracker-anilist">{btn_label}</button>'
                    )
                elif trk_key == "mal":
                    btn_label = "Token" if auth else "Link &rarr;"
                    act_btn = (
                        f'<button data-user="{cw_user_enc}" '
                        'onclick="openMalModal(decodeURIComponent(this.dataset.user))" '
                        f'class="btn-sm cowatch-tracker-action tracker-mal">{btn_label}</button>'
                    )

            tracker_badges.append(
                '<div class="cowatch-tracker-row">'
                '<div class="cowatch-tracker-info">'
                f'<span class="cowatch-tracker-dot is-{badge_class}"></span>'
                f"<strong>{trk_name}</strong><span>({status_txt})</span>"
                f"</div>{act_btn}</div>"
            )

        partner_trackers_html = (
            '<div class="cowatch-partner-trackers">'
            '<div class="cowatch-section-title">'
            "<span>Partner Cloud Tracker Credentials</span>"
            f'<span class="cowatch-partner-name">(@{cw_user_display_esc})</span>'
            "</div>"
            f'<div class="cowatch-tracker-grid">{"".join(tracker_badges)}</div>'
            "</div>"
        )

    rules = view.household_rules
    rule_items: list[str] = []
    projected_count = 1 if view.cw_user else 0
    if view.cw_user:
        if not is_admin:
            default_devices = f"{len(view.cw_devices)} device(s)" if view.cw_devices else "All Devices"
            default_shows = f"{len(view.cw_shows)} show(s)" if view.cw_shows else "No shows configured"
        else:
            default_devices = ", ".join(view.cw_devices) if view.cw_devices else "All Devices"
            default_shows = ", ".join(view.cw_shows) if view.cw_shows else "No shows configured"
        default_media = "Episode, Movie" if view.cowatch_movies else "Episode"
        rule_items.append(
            '<div class="household-rule-card is-projected" data-rule-source="legacy_cowatch">'
            '<div class="household-rule-heading">'
            '<div class="household-rule-title-group">'
            "<strong>Default Co-Watch Partner</strong>"
            '<span class="household-rule-source-badge">Default</span>'
            '<span class="household-rule-status is-active">Active</span>'
            "</div></div>"
            '<div class="household-rule-details">'
            f"<div><span>Targets:</span> <strong>@{cw_user_display_esc}</strong></div>"
            f"<div><span>Players:</span> <strong>📺 {esc(default_devices)}</strong></div>"
            f"<div><span>Media:</span> <strong>🎬 {esc(default_media)}</strong></div>"
            f"<div><span>Shows:</span> <strong>📺 {esc(default_shows)}</strong></div>"
            "</div></div>"
        )
    for r in rules:
        if not is_admin:
            targets_str = ", ".join(f"@{mask_username_fn(t)}" for t in r.targets)
        else:
            targets_str = ", ".join(f"@{t}" for t in r.targets)
        if not targets_str:
            targets_str = "None"

        devices_str = ", ".join(r.devices) if r.devices else "All Devices"
        shows_str = ", ".join(r.shows) if r.shows else "All Shows"
        media_str = ", ".join(m.capitalize() for m in r.media_types) if r.media_types else "All Media"
        status_txt = "Active" if r.enabled else "Paused"
        status_class = "active" if r.enabled else "paused"

        actions_html = ""
        if is_admin:
            rid_esc = url_quote(r.id)
            toggle_label = "Pause" if r.enabled else "Activate"
            actions_html = (
                '<div class="household-rule-actions">'
                f"<button onclick=\"toggleHouseholdRule(decodeURIComponent('{rid_esc}'))\" "
                f'class="btn-sm household-rule-toggle">{toggle_label}</button>'
                f"<button onclick=\"deleteHouseholdRule(decodeURIComponent('{rid_esc}'))\" "
                'class="btn-sm household-rule-delete">&times; Delete</button>'
                "</div>"
            )

        rule_items.append(
            '<div class="household-rule-card">'
            '<div class="household-rule-heading">'
            '<div class="household-rule-title-group">'
            f"<strong>{esc(r.name)}</strong>"
            f'<span class="household-rule-status is-{status_class}">{status_txt}</span>'
            f"</div>{actions_html}</div>"
            '<div class="household-rule-details">'
            f"<div><span>Targets:</span> <strong>{esc(targets_str)}</strong></div>"
            f"<div><span>Players:</span> <strong>📺 {esc(devices_str)}</strong></div>"
            f"<div><span>Media:</span> <strong>🎬 {esc(media_str)}</strong></div>"
            f"<div><span>Shows:</span> <strong>📺 {esc(shows_str)}</strong></div>"
            "</div></div>"
        )
    if rule_items:
        rules_html = "".join(rule_items)
    else:
        rules_html = (
            '<div class="household-rules-empty">No household routing rules configured. '
            "Configure CO_WATCH_USER or create a custom routing rule below.</div>"
        )

    if is_admin:
        show_form_html = (
            '<form onsubmit="event.preventDefault();addCowatchShow();" '
            'autocomplete="off" class="cowatch-show-form">'
            '<div class="cowatch-form-row">'
            '<div class="cowatch-suggestion-wrap">'
            '<input type="search" id="cowatch-show-input" name="cowatch_show_search" '
            'placeholder="Add show (e.g. Severance, Lanterns)..." '
            'class="cowatch-form-input cowatch-show-input" '
            'oninput="onCowatchShowInput(this.value)" '
            'onfocus="onCowatchShowInput(this.value)" '
            'autocomplete="off" data-lpignore="true" data-1p-ignore="true" '
            "onkeydown=\"if(event.key==='Enter')addCowatchShow()\" />"
            '<div id="sonarr-suggestions" class="cowatch-suggestions"></div>'
            "</div>"
            '<button type="submit" class="btn-sm cowatch-add-button">+ Add Show</button>'
            "</div></form>"
            f'<div class="u-margin-top-4px">{sonarr_status_note}</div>'
        )
    else:
        show_form_html = (
            '<div class="u-font-size-12px u-color-text-muted">'
            "Admin access required to add or remove shared shows.</div>"
        )

    toggle_movies_label = "Disable" if view.cowatch_movies else "Enable"
    return render_card_template(
        "cowatch.html",
        {
            "{{MODE_LABEL}}": f"Partner: @{cw_user_display_esc}" if view.cw_user else "Multi-Profile Routing",
            "{{LINK_ACCOUNT_BTN}}": (
                '<button onclick="promptLinkAccount()" class="btn-sm cowatch-link-account">+ Link Account</button>'
                if is_admin
                else ""
            ),
            "{{USERS_BADGES_HTML}}": "".join(user_rows),
            "{{DEVICES_COUNT_BADGE}}": devices_count_badge,
            "{{DEVICE_CHIPS_HTML}}": device_chips_html,
            "{{DEVICE_FORM_HTML}}": device_form_html,
            "{{PARTNER_TRACKERS_HTML}}": partner_trackers_html,
            "{{SHOWS_COUNT}}": str(len(view.cw_shows)),
            "{{FILTER_INPUT_HTML}}": (
                '<input type="text" id="cowatch-filter-input" class="cowatch-filter-input" '
                'placeholder="Filter list..." oninput="filterCowatchChips(this.value)" />'
                if is_admin
                else ""
            ),
            "{{CHIPS_HTML}}": chips_html,
            "{{SHOW_FORM_HTML}}": show_form_html,
            "{{RULE_MOVIES_STR}}": rule_movies_str,
            "{{TOGGLE_MOVIES_BTN}}": (
                '<button id="cowatch-movies-btn" onclick="toggleCowatchMovies()" '
                f'class="btn-sm cowatch-movies-button">Toggle Movies ({toggle_movies_label})</button>'
                if is_admin
                else ""
            ),
            "{{RULES_BADGE}}": str(len(rules) + projected_count),
            "{{NEW_RULE_BTN}}": (
                '<button onclick="openHouseholdRuleModal()" class="btn-sm cowatch-add-button">'
                "+ New Routing Rule</button>"
                if is_admin
                else ""
            ),
            "{{RULES_HTML}}": rules_html,
        },
    )
