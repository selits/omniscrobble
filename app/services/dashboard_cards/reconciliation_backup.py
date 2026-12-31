"""Library reconciliation and system backup/observability card renderers."""

from __future__ import annotations

import datetime

from app.services.dashboard_cards.html_utils import esc, render_card_template, safe_http_url
from app.services.dashboard_cards.models import ReconciliationCardView


def _format_utc_timestamp(raw: str | None, fallback: str) -> str:
    if not raw:
        return fallback
    try:
        dt = datetime.datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return dt.strftime("%b %d, %H:%M UTC")
    except Exception:
        return str(raw)[:16]


def render_reconciliation_card(view: ReconciliationCardView) -> str:
    """Render two-way library reconciliation and automated cloud sync card."""
    server_status_badges: list[str] = []
    if view.plex_configured:
        st = "Online" if view.plex_connected else "Unreachable"
        cls = "online" if view.plex_connected else "offline"
        server_status_badges.append(f'<span class="reconcile-server-status is-{cls}">● Plex {st}</span>')
    if view.jellyfin_configured:
        st = "Online" if view.jellyfin_connected else "Unreachable"
        cls = "online" if view.jellyfin_connected else "offline"
        server_status_badges.append(f'<span class="reconcile-server-status is-{cls}">● Jellyfin {st}</span>')
    if view.emby_configured:
        st = "Online" if view.emby_connected else "Unreachable"
        cls = "online" if view.emby_connected else "offline"
        server_status_badges.append(f'<span class="reconcile-server-status is-{cls}">● Emby {st}</span>')

    if not server_status_badges:
        server_status_badges.append(
            '<span class="reconcile-server-status is-unconfigured">● Direct API Not Configured</span>'
        )
    server_badges_html = " ".join(server_status_badges)

    auto_sync_badge = (
        f'<span class="reconcile-schedule-badge">Periodic: Every {view.interval_minutes}m</span>'
        if view.interval_minutes > 0
        else '<span class="reconcile-schedule-badge is-manual">Periodic: Manual</span>'
    )

    bg_run_display = esc(_format_utc_timestamp(view.bg_last_run, "Never"))
    bg_next_display = esc(_format_utc_timestamp(view.bg_next_run, "Manual"))
    bg_status_class = (
        "success"
        if view.bg_status_text == "success"
        else ("partial" if view.bg_status_text == "partial_error" else "idle")
    )
    bg_status_esc = esc(view.bg_status_text)

    cloud_sync_btn = (
        '<button onclick="triggerBackgroundCloudSync(this)" '
        'class="btn-sm cloud-sync-action">⚡ Run Cloud Sync Now</button>'
        if view.is_admin
        else ""
    )
    cloud_sync_panel_html = (
        '<div class="cloud-sync-panel"><div class="cloud-sync-details">'
        f"<span>Automated Cloud Sync: <strong>Every {view.bg_interval_hours}h</strong></span>"
        f"<span>Last Run: <strong>{bg_run_display}</strong> "
        f'(<span class="cloud-sync-status is-{bg_status_class}">{bg_status_esc}</span>)</span>'
        f'<span>Next: <strong class="cloud-sync-next">{bg_next_display}</strong></span>'
        '<span>Export: <strong class="cloud-sync-export">Letterboxd CSV</strong></span>'
        f"</div><div>{cloud_sync_btn}</div></div>"
    )

    any_server_configured = view.plex_configured or view.jellyfin_configured or view.emby_configured
    if any_server_configured:
        cfg_btn = (
            '<button onclick="openReconcileSettingsModal()" '
            'class="btn-sm reconcile-button reconcile-button-secondary">⚙️ Configure</button>'
            if view.is_admin
            else '<button onclick="openUnlockModal()" class="btn-sm reconcile-button" >🔒 Configure</button>'
        )
        review_btn = (
            '<button onclick="openReconcileModal(true)" '
            'class="btn-sm reconcile-button reconcile-button-primary">🔍 Review Discrepancies</button>'
            if view.is_admin
            else '<button onclick="openUnlockModal()" class="btn-sm reconcile-button">🔒 Review Discrepancies</button>'
        )
        active_srv_esc = esc(view.active_server.capitalize())
        quick_sync_btn = (
            '<button onclick="quickReconcileTraktToPlex(this)" '
            'class="btn-sm reconcile-button reconcile-button-sync">'
            f"⚡ Quick Sync (Trakt &rarr; {active_srv_esc})</button>"
            if view.is_admin
            else ""
        )
        return render_card_template(
            "reconciliation_configured.html",
            {
                "{{SERVER_BADGES_HTML}}": server_badges_html,
                "{{AUTO_SYNC_BADGE}}": auto_sync_badge,
                "{{DIFF_COUNT}}": str(view.diff_count),
                "{{RATINGS_TXT}}": "Enabled" if view.sync_ratings else "Disabled",
                "{{STARTUP_TXT}}": "Active" if view.sync_on_startup else "Off",
                "{{CFG_BTN}}": cfg_btn,
                "{{REVIEW_BTN}}": review_btn,
                "{{QUICK_SYNC_BTN}}": quick_sync_btn,
                "{{CLOUD_SYNC_PANEL_HTML}}": cloud_sync_panel_html,
            },
        )

    setup_btn = (
        '<button onclick="openReconcileSettingsModal()" '
        'class="btn-sm reconcile-button reconcile-button-primary">⚙️ Set Up Connection</button>'
        if view.is_admin
        else '<button onclick="openUnlockModal()" class="btn-sm reconcile-button">🔒 Set Up Connection</button>'
    )
    return render_card_template(
        "reconciliation_unconfigured.html",
        {
            "{{SETUP_BTN}}": setup_btn,
            "{{REPO_URL}}": safe_http_url(view.repo_url, default="https://github.com/selits/omniscrobble"),
            "{{CLOUD_SYNC_PANEL_HTML}}": cloud_sync_panel_html,
        },
    )


def render_backup_card(is_admin: bool) -> str:
    """Render system operations, backup download/restore, and observability card."""
    logs_btn = (
        '<button onclick="openLogsModal()" class="btn-sm diagnostics-action-button is-admin">📜 View Logs</button>'
        if is_admin
        else (
            '<button onclick="openUnlockModal()" class="btn-sm diagnostics-action-button" '
            'title="Admin unlock required to view logs">🔒 View Logs</button>'
        )
    )
    if is_admin:
        backup_actions_html = (
            '<input type="password" id="backup-passphrase-input" autocomplete="new-password" '
            'placeholder="Optional passphrase (AES-256-GCM)" '
            'aria-label="Optional backup encryption passphrase" class="activity-search" />'
            '<button type="button" onclick="downloadBackup()" '
            'class="btn-sm backup-action-button backup-download-button">'
            "💾 Download Backup</button>"
            '<label class="btn-sm backup-action-button backup-restore-button">'
            "📤 Restore Backup"
            '<input type="file" id="backup-file-input" accept=".zip,.json,.enc" '
            'onchange="uploadBackup(this)" hidden />'
            "</label>"
            '<button onclick="openTestWebhookModal()" class="btn-sm backup-action-button backup-test-button">'
            "🧪 Test Webhook</button>"
        )
    else:
        backup_actions_html = (
            '<div class="backup-admin-hint">Admin authorization required to download or restore server backups.</div>'
        )

    return render_card_template(
        "backup.html",
        {
            "{{LOGS_BTN}}": logs_btn,
            "{{BACKUP_ACTIONS_HTML}}": backup_actions_html,
        },
    )
