#!/usr/bin/env python3
"""
Generate a self-contained, interactive static Demo dashboard for GitHub Pages.
Outputs to docs/index.html with an embedded in-memory API simulator.
"""

import argparse
import html
import json
import sys
from pathlib import Path

# Ensure project root is in sys.path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.main import (  # noqa: E402
    APP_VERSION,
    DASHBOARD_HTML,
    OMNISCROBBLE_ICON_SVG,
    REPO_URL,
    format_action_label,
    render_status_badge,
)
from app.services.analytics_manager import AnalyticsManager  # noqa: E402
from app.services.dashboard_renderer import dashboard_renderer, render_tracker_delivery_badges  # noqa: E402
from app.services.demo_manager import DemoManager  # noqa: E402
from scripts.build_dashboard_bundle import OUTPUT as DASHBOARD_BUNDLE_PATH  # noqa: E402
from scripts.build_dashboard_bundle import build_bundle  # noqa: E402

# Fixed UTC reference timestamp so generated demo HTML is byte-reproducible across runs and CI.
DEMO_REFERENCE_TIMESTAMP = 1767110400.0


def render_static_demo() -> tuple[dict[str, str], str]:
    """Render all deterministic text artifacts for the standalone GitHub Pages demo."""
    static_demo_mgr = DemoManager(
        analytics=AnalyticsManager(clock=lambda: DEMO_REFERENCE_TIMESTAMP),
        clock=lambda: DEMO_REFERENCE_TIMESTAMP,
    )
    dashboard_bundle = build_bundle()

    # 1. Prepare demo datasets from deterministic DemoManager
    demo_playback = static_demo_mgr.get_demo_playback()
    demo_shows = static_demo_mgr.get_demo_cowatch_shows()
    demo_devices = static_demo_mgr.get_demo_cowatch_devices()
    demo_events = static_demo_mgr.get_demo_events()
    demo_up_next = static_demo_mgr.get_demo_up_next()
    demo_shows_lower = {s.lower() for s in demo_shows}
    for ev in demo_events:
        show = ev.get("show_title") or (ev.get("title") if ev.get("type") == "show" else None)
        if not show and ev.get("media_payload") and ev.get("media_payload", {}).get("media_type") == "show":
            show = ev["media_payload"].get("title")
        ev["is_cowatch_show"] = (show.lower() in demo_shows_lower) if show else False
    demo_logs = static_demo_mgr.get_demo_logs(lines=60)
    demo_stats = static_demo_mgr.get_demo_stats()
    demo_reconciliation = static_demo_mgr.get_demo_reconciliation()
    demo_s2s_reconciliation = static_demo_mgr.get_demo_server_to_server_reconciliation("plex", "jellyfin")
    demo_diagnostics_bundle = static_demo_mgr.get_demo_diagnostics_bundle(app_version=APP_VERSION)
    sonarr_catalog = static_demo_mgr.SONARR_CATALOG

    # 2. Render initial static HTML template variables
    demo_banner = (
        '<div style="background:linear-gradient(90deg, #1e3a8a, #0284c7);color:#ffffff;padding:12px 18px;'
        "border-radius:10px;margin-bottom:20px;display:flex;justify-content:space-between;align-items:center;"
        'box-shadow:0 4px 6px -1px rgba(0,0,0,0.3);flex-wrap:wrap;gap:10px;">'
        '<div style="display:flex;align-items:center;gap:10px;">'
        '<span style="font-size:20px;">🎭</span>'
        "<div>"
        '<strong style="color:#ffffff;font-size:14px;">Live Interactive Demo:</strong>'
        '<span style="color:#e0f2fe;font-size:13px;margin-left:6px;">'
        "Experience the Omniscrobble dashboard live in your browser. All interactions are simulated client-side with zero server dependencies."
        "</span>"
        "</div>"
        "</div>"
        f'<a href="{REPO_URL}" style="background:rgba(255,255,255,0.2);color:#ffffff;text-decoration:none;'
        "padding:6px 14px;border-radius:6px;font-weight:600;font-size:12px;transition:background 0.15s;"
        'display:inline-flex;align-items:center;gap:6px;" '
        "onmouseover=\"this.style.background='rgba(255,255,255,0.3)'\" "
        "onmouseout=\"this.style.background='rgba(255,255,255,0.2)'\">"
        "⭐ View on GitHub &rarr;</a>"
        "</div>"
    )

    demo_header_btn = (
        f'<a href="{REPO_URL}" class="btn-sm" style="background:#1e293b;border:1px solid #334155;color:#38bdf8;'
        'text-decoration:none;font-weight:600;display:inline-flex;align-items:center;gap:5px;">'
        "⭐ Star on GitHub</a>"
    )

    demo_settings_header_btn = (
        '<button onclick="openSettingsModal()" class="btn-sm" '
        'style="background:#1e293b;border:1px solid #475569;color:#f8fafc;padding:6px 12px;font-size:12px;cursor:pointer;'
        'display:inline-flex;align-items:center;gap:6px;white-space:nowrap;font-weight:600;" '
        'title="Configure Media Servers, Trackers, and Automation"><span>⚙️</span><span>Settings Hub</span></button>'
    )

    demo_footer_link = (
        f'<a href="{REPO_URL}" target="_blank" rel="noopener noreferrer" style="color:#38bdf8;text-decoration:none;font-weight:600;">'
        "GitHub Repository &rarr;</a>"
    )

    status_badge = (
        '<span style="background:#10b981;color:#fff;padding:6px 14px;border-radius:9999px;font-size:12px;font-weight:600;display:inline-flex;align-items:center;gap:6px;">'
        "● Connected as @demo_viewer &bull; Demo</span>"
    )

    admin_btn = (
        '<span style="font-size:12px;color:#38bdf8;background:#1e293b;border:1px solid #334155;padding:4px 10px;border-radius:6px;font-weight:600;">'
        "👑 Demo Admin</span>"
    )

    # Active Playback Card
    badge_color = "#10b981"
    stream_prog_text = f"{demo_playback['progress']:.1f}% • 18m left"
    user_dev = f"• {demo_playback['username']} on {demo_playback['player']} ({demo_playback['device']})"

    active_playback_card_html = f"""
        <div id="active-playback-card" class="card" data-movie-threshold="90" data-episode-threshold="80"
            style="border-left: 4px solid {badge_color}; margin-bottom: 24px; display: block;">
            <div style="display:flex; justify-content:space-between; align-items:flex-start; flex-wrap:wrap; gap:12px;">
                <div>
                    <div style="display:flex; align-items:center; gap:8px; margin-bottom:4px;">
                        <span id="stream-pulse-indicator" class="pulse-indicator" style="background:{badge_color};"></span>
                        <span style="font-size:12px; font-weight:700; text-transform:uppercase; letter-spacing:0.5px; color:{badge_color};" id="stream-state-badge">Currently Streaming</span>
                        <span style="font-size:12px; color:#94a3b8;" id="stream-user-device">{user_dev}</span>
                    </div>
                    <h2 style="margin:4px 0 8px 0; font-size:18px; color:#f8fafc;" id="stream-title">{demo_playback["title"]}</h2>
                </div>
                <div id="stream-actions" class="playback-actions">
                    <button type="button" id="stream-manual-pause-btn" class="btn-sm playback-manual-btn" hidden>Pause</button>
                    <button type="button" id="stream-manual-resume-btn" class="btn-sm playback-manual-btn" hidden>Resume</button>
                    <button type="button" id="stream-manual-finish-btn" class="btn-sm playback-manual-btn playback-manual-btn-primary" hidden>Finish Now</button>
                    <button type="button" id="stream-manual-cancel-btn" class="btn-sm playback-manual-btn playback-manual-btn-danger" hidden>Cancel</button>
                    <a id="stream-trakt-link" href="{demo_playback["trakt_url"]}" target="_blank" rel="noopener" class="btn-sm" style="background:#334155; color:#38bdf8; text-decoration:none; display:inline-flex; align-items:center; gap:4px;">View on Trakt ↗</a>
                </div>
            </div>
            <div style="margin-top:12px;">
                <div style="display:flex; justify-content:space-between; font-size:12px; color:#94a3b8; margin-bottom:6px;">
                    <span id="stream-progress-label">Playback Progress</span>
                    <span id="stream-progress-text" style="font-weight:600; color:#f8fafc;">{stream_prog_text}</span>
                </div>
                <div id="stream-progress-track"
                    style="background:#0f172a; border-radius:9999px; height:8px; overflow:hidden;
                        border:1px solid #334155;">
                    <div id="stream-progress-bar" style="background:{badge_color}; height:100%; width:{demo_playback["progress"]}%; border-radius:9999px; transition: width 0.4s ease;"></div>
                </div>
                <div id="stream-threshold-status" class="playback-threshold-status"
                    style="margin-top:8px; font-size:12px; color:#94a3b8;"></div>
                <div id="stream-delivery-status" class="playback-threshold-status" hidden
                    style="margin-top:4px; font-size:12px; color:#94a3b8;"></div>
            </div>
            <div id="stream-extra-sessions" class="playback-extra-sessions" role="list" aria-label="Additional active playback sessions" hidden></div>
        </div>
    """

    # Shared Shows Chips
    chips_html = "".join(
        [
            f'<span class="cowatch-chip" data-title="{html.escape(s.lower())}" style="background:#1e293b;border:1px solid #334155;color:#e2e8f0;padding:3px 9px;border-radius:9999px;font-size:12px;display:inline-flex;align-items:center;margin:2px 3px;">'
            f'{html.escape(s)}<button data-show="{html.escape(s)}" onclick="removeCowatchShow(decodeURIComponent(this.dataset.show))" title="Remove {html.escape(s)}" class="cowatch-chip-del">&times;</button></span>'
            for s in sorted(demo_shows, key=lambda x: x.lower())
        ]
    )

    # Allowed Devices Chips
    device_chips_html = (
        "".join(
            [
                f'<span class="cowatch-device-chip" data-title="{html.escape(d.lower())}" style="background:#1e293b;border:1px solid #334155;color:#e2e8f0;padding:3px 9px;border-radius:9999px;font-size:12px;display:inline-flex;align-items:center;margin:2px 3px;">'
                f'📺 {html.escape(d)}<button data-device="{html.escape(d)}" onclick="removeCowatchDevice(decodeURIComponent(this.dataset.device))" title="Remove {html.escape(d)}" class="cowatch-chip-del">&times;</button></span>'
                for d in sorted(demo_devices, key=lambda x: x.lower())
            ]
        )
        if demo_devices
        else '<span style="color:#64748b;font-size:12px;font-style:italic;">All devices allowed (no device filtering). Playback on any player triggers co-watch.</span>'
    )

    users_badges_html = """
        <div class="cowatch-account-row">
            <div class="cowatch-account-info">
                <span class="cowatch-account-name">@demo_viewer</span>
                <span style="background:#1e3a8a;color:#93c5fd;font-size:10px;padding:2px 6px;border-radius:4px;flex-shrink:0;">Default</span>
            </div>
            <div class="cowatch-account-status">
                <span style="color:#10b981;font-size:12px;font-weight:500;">● Connected</span>
            </div>
        </div>
        <div class="cowatch-account-row">
            <div class="cowatch-account-info">
                <span class="cowatch-account-name">@demo_partner</span>
                <span style="background:#701a75;color:#f5d0fe;font-size:10px;padding:2px 6px;border-radius:4px;flex-shrink:0;">Partner</span>
            </div>
            <div class="cowatch-account-status">
                <span style="color:#10b981;font-size:12px;font-weight:500;">● Connected</span>
            </div>
        </div>
    """

    cowatch_card_html = f"""
    <div class="card">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px;flex-wrap:wrap;gap:8px;">
            <h3 style="margin:0;display:flex;align-items:center;gap:8px;">
                <span>👥</span> Watch Together & Multi-User Accounts
            </h3>
            <span style="background:#0f172a;border:1px solid #334155;color:#38bdf8;padding:4px 10px;border-radius:6px;font-size:12px;font-weight:600;">
                Partner: @demo_partner
            </span>
        </div>
        <p style="color:#94a3b8;font-size:13px;margin-bottom:16px;line-height:1.5;">
            Dual-scrobble watched shows to your partner's Trakt account automatically, without syncing your solo shows.
        </p>
        <!-- Top Section: Targeting & Destinations (Accounts & Devices side-by-side) -->
        <div class="cowatch-grid">
            <div>
                <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;">
                    <div style="font-size:13px;font-weight:600;color:#f1f5f9;">Linked Trakt Accounts</div>
                    <button onclick="alert('In real mode, this connects secondary Trakt accounts via OAuth.')" class="btn-sm" style="background:#334155;color:#38bdf8;">+ Link Account</button>
                </div>
                <div>
                    {users_badges_html}
                </div>
            </div>
            <div>
                <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;gap:8px;">
                    <div style="font-size:13px;font-weight:600;color:#f1f5f9;display:flex;align-items:center;gap:6px;">
                        <span>Allowed Devices Whitelist</span>
                        <span id="cowatch-devices-count-badge" style="background:#1e293b;border:1px solid #334155;color:#38bdf8;padding:1px 6px;border-radius:9999px;font-size:11px;font-weight:700;">{len(demo_devices) if demo_devices else "All"}</span>
                    </div>
                </div>
                <div id="cowatch-devices-chips-container" class="custom-scroll" style="background:#0f172a;border:1px solid #334155;border-radius:8px;padding:8px 10px;min-height:44px;max-height:140px;overflow-y:auto;margin-bottom:10px;display:flex;flex-wrap:wrap;align-content:flex-start;align-items:center;">
                    {device_chips_html}
                </div>
                <form onsubmit="event.preventDefault();addCowatchDevice();" autocomplete="off" style="margin:0;">
                    <div class="cowatch-form-row">
                        <input type="text" id="cowatch-device-input" name="cowatch_device" placeholder="Add device (e.g. Apple TV, Shield TV)..."
                               style="flex:1;min-width:0;background:#0f172a;border:1px solid #475569;border-radius:6px;padding:8px 12px;color:#f8fafc;font-size:13px;outline:none;"
                               autocomplete="off" />
                        <button type="submit" class="btn-sm" style="background:#2563eb;color:#fff;font-weight:600;padding:8px 14px;white-space:nowrap;flex-shrink:0;">+ Add Device</button>
                    </div>
                </form>
                <div style="margin-top:4px;font-size:11px;color:#64748b;">
                    Leave empty to allow all devices. When configured, co-watching only dual-scrobbles on these players.
                </div>
            </div>
        </div>

        <!-- Partner Connected Trackers -->
        <div style="margin-top:16px;border-top:1px solid #334155;padding-top:14px;">
            <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;">
                <div style="font-size:13px;font-weight:600;color:#f1f5f9;display:flex;align-items:center;gap:6px;">
                    <span>Partner Multi-Tracker Cloud Destinations (@demo_partner)</span>
                </div>
                <span style="font-size:11px;color:#94a3b8;">Multi-Tracker Co-Watch</span>
            </div>
            <div style="display:grid;grid-template-columns:repeat(auto-fit, minmax(180px, 1fr));gap:8px;">
                <div style="background:#0f172a;border:1px solid #334155;border-radius:6px;padding:6px 10px;display:flex;align-items:center;justify-content:space-between;gap:8px;">
                    <div style="display:flex;align-items:center;gap:6px;">
                        <span style="display:inline-block;width:8px;height:8px;border-radius:50%;background:#10b981;"></span>
                        <strong style="font-size:12px;color:#f1f5f9;">Trakt</strong>
                    </div>
                    <span style="font-size:11px;color:#10b981;">Connected</span>
                </div>
                <div style="background:#0f172a;border:1px solid #334155;border-radius:6px;padding:6px 10px;display:flex;align-items:center;justify-content:space-between;gap:8px;">
                    <div style="display:flex;align-items:center;gap:6px;">
                        <span style="display:inline-block;width:8px;height:8px;border-radius:50%;background:#10b981;"></span>
                        <strong style="font-size:12px;color:#f1f5f9;">Simkl</strong>
                    </div>
                    <span style="font-size:11px;color:#10b981;">Connected</span>
                </div>
                <div style="background:#0f172a;border:1px solid #334155;border-radius:6px;padding:6px 10px;display:flex;align-items:center;justify-content:space-between;gap:8px;">
                    <div style="display:flex;align-items:center;gap:6px;">
                        <span style="display:inline-block;width:8px;height:8px;border-radius:50%;background:#10b981;"></span>
                        <strong style="font-size:12px;color:#f1f5f9;">AniList</strong>
                    </div>
                    <span style="font-size:11px;color:#10b981;">Connected</span>
                </div>
                <div style="background:#0f172a;border:1px solid #334155;border-radius:6px;padding:6px 10px;display:flex;align-items:center;justify-content:space-between;gap:8px;">
                    <div style="display:flex;align-items:center;gap:6px;">
                        <span style="display:inline-block;width:8px;height:8px;border-radius:50%;background:#64748b;"></span>
                        <strong style="font-size:12px;color:#f1f5f9;">MyAnimeList</strong>
                    </div>
                    <span style="font-size:11px;color:#64748b;">Not Linked</span>
                </div>
            </div>
        </div>

        <!-- Bottom Section: Shared Media & Shows Whitelist (Full Width) -->
        <div style="margin-top:20px;border-top:1px solid #334155;padding-top:16px;">
            <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;gap:8px;flex-wrap:wrap;">
                <div style="font-size:13px;font-weight:600;color:#f1f5f9;display:flex;align-items:center;gap:6px;">
                    <span>Shared Shows Whitelist</span>
                    <span id="cowatch-count-badge" style="background:#1e293b;border:1px solid #334155;color:#38bdf8;padding:1px 6px;border-radius:9999px;font-size:11px;font-weight:700;">{len(demo_shows)}</span>
                </div>
                <input type="text" id="cowatch-filter-input" placeholder="Filter list..." oninput="filterCowatchChips(this.value)" style="background:#0f172a;border:1px solid #334155;border-radius:4px;padding:3px 8px;color:#f8fafc;font-size:11px;outline:none;width:130px;" />
            </div>
            <div id="cowatch-chips-container" class="custom-scroll" style="background:#0f172a;border:1px solid #334155;border-radius:8px;padding:10px 12px;min-height:54px;max-height:220px;overflow-y:auto;margin-bottom:10px;display:flex;flex-wrap:wrap;align-content:flex-start;align-items:center;">
                {chips_html}
            </div>
            <form onsubmit="event.preventDefault();addCowatchShow();" autocomplete="off" style="margin:0;">
                <div class="cowatch-form-row">
                    <div style="flex:1;min-width:0;position:relative;">
                        <input type="search" id="cowatch-show-input" name="cowatch_show_search" placeholder="Add show (e.g. Yellowstone, Severance)..."
                               style="width:100%;box-sizing:border-box;background:#0f172a;border:1px solid #475569;border-radius:6px;padding:8px 12px;color:#f8fafc;font-size:13px;outline:none;"
                               oninput="onCowatchShowInput(this.value)"
                               onfocus="onCowatchShowInput(this.value)"
                               autocomplete="off"
                               data-lpignore="true"
                               data-1p-ignore="true"
                               onkeydown="if(event.key==='Enter')addCowatchShow()" />
                        <div id="sonarr-suggestions" style="display:none;position:absolute;top:100%;left:0;right:0;background:#1e293b;border:1px solid #3b82f6;border-radius:6px;margin-top:4px;max-height:220px;overflow-y:auto;z-index:100;box-shadow:0 10px 15px -3px rgba(0,0,0,0.7);"></div>
                    </div>
                    <button type="submit" class="btn-sm" style="background:#2563eb;color:#fff;font-weight:600;padding:8px 14px;white-space:nowrap;flex-shrink:0;">+ Add Show</button>
                </div>
            </form>
            <div style="margin-top:4px;">
                <span style="color:#10b981;font-size:11px;font-weight:500;display:inline-flex;align-items:center;gap:4px;">✓ Connected to Sonarr (type to search library)</span>
            </div>
            <div style="margin-top:10px;font-size:12px;color:#94a3b8;display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
                <span>Movies: <strong id="cowatch-movies-status">Disabled</strong></span>
                <button id="cowatch-movies-btn" onclick="toggleCowatchMovies()" class="btn-sm" style="padding:2px 8px;font-size:11px;background:#334155;border:1px solid #475569;">Toggle Movies (Enable)</button>
            </div>
        </div>
    </div>
    """

    reconcile_card_html = f"""
    <div class="card">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px;flex-wrap:wrap;gap:8px;">
            <h3 style="margin:0;display:flex;align-items:center;gap:8px;">
                <span>🔄</span> Two-Way Library Reconciliation & Reverse Sync
            </h3>
            <div style="display:flex;align-items:center;gap:8px;">
                <span style="color:#10b981;font-size:12px;font-weight:600;">● Plex API Connected</span>
                <span style="background:#0f172a;border:1px solid #334155;color:#94a3b8;padding:2px 8px;border-radius:4px;font-size:11px;">Periodic: Every 30m</span>
            </div>
        </div>
        <p style="color:#94a3b8;font-size:13px;margin-bottom:16px;line-height:1.5;">
            Bi-directional sync matches watched history and ratings between your media server and Trakt
            &mdash; or directly between Plex, Jellyfin, and Emby &mdash; with automatic echo-loop suppression.
        </p>
        <div style="background:#0f172a;border:1px solid #334155;border-radius:8px;padding:14px;display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px;">
            <div>
                <div style="font-size:14px;font-weight:600;color:#f8fafc;display:flex;align-items:center;gap:6px;">
                    <span>Pending Discrepancies</span>
                    <span id="reconcile-diff-badge" style="background:#1e293b;border:1px solid #334155;color:#38bdf8;padding:1px 8px;border-radius:9999px;font-size:12px;font-weight:700;">{len(demo_reconciliation)}</span>
                </div>
                <div style="font-size:12px;color:#94a3b8;margin-top:4px;">
                    Ratings sync: Enabled &bull; Startup sync: Active
                </div>
            </div>
            <div style="display:flex;gap:8px;flex-wrap:wrap;">
                <button onclick="openReconcileSettingsModal()" class="btn-sm" style="background:#1e293b;border:1px solid #334155;color:#f8fafc;font-weight:600;display:inline-flex;align-items:center;gap:6px;padding:8px 14px;">⚙️ Configure</button>
                <button onclick="openReconcileModal(true)" class="btn-sm" style="background:#0284c7;color:#fff;font-weight:600;display:inline-flex;align-items:center;gap:6px;padding:8px 14px;">🔍 Review Discrepancies</button>
                <button onclick="quickReconcileTraktToPlex(this)" class="btn-sm" style="background:#10b981;color:#fff;font-weight:600;display:inline-flex;align-items:center;gap:6px;padding:8px 14px;">⚡ Quick Sync (Trakt &rarr; Plex)</button>
            </div>
        </div>
        <div style="margin-top:12px;background:#090d16;border:1px solid #1e293b;border-radius:6px;padding:10px 14px;display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;font-size:12px;">
            <div style="display:flex;align-items:center;gap:12px;flex-wrap:wrap;color:#94a3b8;">
                <span>Automated Cloud Sync: <strong style="color:#f1f5f9;">Every 24h</strong></span>
                <span>Last Run: <strong style="color:#f1f5f9;">Today, 14:30 UTC</strong> (<span style="color:#10b981;">success</span>)</span>
                <span>Next: <strong style="color:#38bdf8;">Tomorrow, 14:30 UTC</strong></span>
                <span>Export: <strong style="color:#10b981;">Letterboxd CSV</strong></span>
            </div>
            <div>
                <button onclick="triggerBackgroundCloudSync(this)" class="btn-sm" style="background:#1e293b;border:1px solid #334155;color:#38bdf8;font-weight:600;padding:4px 10px;">⚡ Run Cloud Sync Now</button>
            </div>
        </div>
    </div>
    """

    analytics_card_html = dashboard_renderer.render_analytics_card(
        static_demo_mgr.get_demo_analytics_summary(),
        is_admin=True,
    )

    backup_card_html = f"""
    <div class="card">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px;flex-wrap:wrap;gap:8px;">
            <h3 style="margin:0;display:flex;align-items:center;gap:8px;">
                <span>💾</span> System Operations & Observability
            </h3>
            <div style="display:flex;gap:8px;align-items:center;">
                <button onclick="openLogsModal()" class="btn-sm" style="background:#1e293b;border:1px solid #3b82f6;color:#60a5fa;display:inline-flex;align-items:center;gap:6px;cursor:pointer;font-weight:600;">📜 View Logs</button>
                <a href="{REPO_URL}#readme" target="_blank" rel="noopener" class="btn-sm" style="background:#0f172a;border:1px solid #334155;color:#38bdf8;text-decoration:none;">📊 Prometheus /metrics ↗</a>
            </div>
        </div>
        <p style="color:#94a3b8;font-size:13px;margin-bottom:16px;line-height:1.5;">
            Export or restore your configuration, multi-user Trakt tokens, co-watch whitelist, and inspect live service logs.
        </p>
        <div style="display:flex;flex-wrap:wrap;gap:12px;align-items:center;">
            <button onclick="alert('In real mode, this downloads a timestamped backup zip with your tokens and settings.')" class="btn-sm" style="background:#0284c7;color:#fff;padding:8px 16px;font-weight:600;display:inline-flex;align-items:center;gap:6px;cursor:pointer;border:none;">
                💾 Download Backup (.zip)
            </button>
            <button onclick="alert('In real mode, this restores your configuration and SQLite retry database from a zip backup.')" class="btn-sm" style="background:#1e293b;border:1px solid #475569;color:#e2e8f0;padding:8px 16px;font-weight:600;cursor:pointer;display:inline-flex;align-items:center;gap:6px;">
                📤 Restore Backup (.zip)
            </button>
            <button onclick="openTestWebhookModal()" class="btn-sm" style="background:#4338ca;color:#fff;border:1px solid #6366f1;padding:8px 16px;font-weight:600;cursor:pointer;display:inline-flex;align-items:center;gap:6px;">
                🧪 Test Webhook
            </button>
        </div>
    </div>
    """

    ecosystem_card_html = """
    <div class="card">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px;flex-wrap:wrap;gap:8px;">
            <h3 style="margin:0;display:flex;align-items:center;gap:8px;">
                <span>🌐</span> Multi-Server Ecosystem
            </h3>
            <span style="background:#0f172a;border:1px solid #334155;color:#10b981;padding:4px 10px;border-radius:6px;font-size:12px;font-weight:600;display:inline-flex;align-items:center;gap:6px;">
                <span style="width:7px;height:7px;border-radius:50%;background:#10b981;display:inline-block;"></span>
                5/5 Services Healthy
            </span>
        </div>
        <p style="color:#94a3b8;font-size:13px;margin-bottom:14px;line-height:1.5;">
            Unified operational topology across all media servers and automated acquisition engines.
        </p>
        <div style="display:grid;grid-template-columns:repeat(auto-fit, minmax(270px, 1fr));gap:10px;">
            <div class="eco-card" style="background:#0f172a;border:1px solid #334155;border-radius:8px;padding:12px 14px;display:flex;flex-direction:column;justify-content:space-between;gap:8px;">
                <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;">
                    <div style="display:flex;align-items:center;gap:8px;min-width:0;">
                        <span style="font-size:18px;flex-shrink:0;">🔶</span>
                        <div style="min-width:0;">
                            <div style="font-size:13px;font-weight:600;color:#f8fafc;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">Plex Media Server</div>
                            <div style="font-size:11px;color:#64748b;">Media Server</div>
                        </div>
                    </div>
                    <span style="background:#064e3b;border:1px solid #059669;color:#10b981;font-size:11px;font-weight:600;padding:2px 8px;border-radius:9999px;white-space:nowrap;flex-shrink:0;">Online</span>
                </div>
                <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-top:2px;">
                    <div style="font-size:11px;color:#94a3b8;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:1;" title="Local Server (Port 32400)">Local Server (Port 32400)</div>
                    <button onclick="toggleSetting('server', 'plex', false, this)" class="btn-sm" style="display:inline-flex;align-items:center;gap:4px;padding:3px 9px;font-size:11px;font-weight:500;border-radius:6px;background:#1e293b;border:1px solid #475569;color:#cbd5e1;cursor:pointer;white-space:nowrap;line-height:1.2;flex-shrink:0;" title="Disable Plex"><span>⏸</span><span>Disable</span></button>
                </div>
            </div>
            <div class="eco-card" style="background:#0f172a;border:1px solid #334155;border-radius:8px;padding:12px 14px;display:flex;flex-direction:column;justify-content:space-between;gap:8px;">
                <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;">
                    <div style="display:flex;align-items:center;gap:8px;min-width:0;">
                        <span style="font-size:18px;flex-shrink:0;">🟣</span>
                        <div style="min-width:0;">
                            <div style="font-size:13px;font-weight:600;color:#f8fafc;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">Jellyfin</div>
                            <div style="font-size:11px;color:#64748b;">Media Server</div>
                        </div>
                    </div>
                    <span style="background:#0c4a6e;border:1px solid #0284c7;color:#38bdf8;font-size:11px;font-weight:600;padding:2px 8px;border-radius:9999px;white-space:nowrap;flex-shrink:0;">Ready</span>
                </div>
                <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-top:2px;">
                    <div style="font-size:11px;color:#94a3b8;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:1;" title="Webhook Ingestion Active">Webhook Ingestion Active</div>
                    <button onclick="toggleSetting('server', 'jellyfin', false, this)" class="btn-sm" style="display:inline-flex;align-items:center;gap:4px;padding:3px 9px;font-size:11px;font-weight:500;border-radius:6px;background:#1e293b;border:1px solid #475569;color:#cbd5e1;cursor:pointer;white-space:nowrap;line-height:1.2;flex-shrink:0;" title="Disable Jellyfin"><span>⏸</span><span>Disable</span></button>
                </div>
            </div>
            <div class="eco-card" style="background:#0f172a;border:1px solid #334155;border-radius:8px;padding:12px 14px;display:flex;flex-direction:column;justify-content:space-between;gap:8px;">
                <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;">
                    <div style="display:flex;align-items:center;gap:8px;min-width:0;">
                        <span style="font-size:18px;flex-shrink:0;">🟢</span>
                        <div style="min-width:0;">
                            <div style="font-size:13px;font-weight:600;color:#f8fafc;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">Emby Server</div>
                            <div style="font-size:11px;color:#64748b;">Media Server</div>
                        </div>
                    </div>
                    <span style="background:#0c4a6e;border:1px solid #0284c7;color:#38bdf8;font-size:11px;font-weight:600;padding:2px 8px;border-radius:9999px;white-space:nowrap;flex-shrink:0;">Ready</span>
                </div>
                <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-top:2px;">
                    <div style="font-size:11px;color:#94a3b8;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:1;" title="Webhook Ingestion Active">Webhook Ingestion Active</div>
                    <button onclick="toggleSetting('server', 'emby', false, this)" class="btn-sm" style="display:inline-flex;align-items:center;gap:4px;padding:3px 9px;font-size:11px;font-weight:500;border-radius:6px;background:#1e293b;border:1px solid #475569;color:#cbd5e1;cursor:pointer;white-space:nowrap;line-height:1.2;flex-shrink:0;" title="Disable Emby"><span>⏸</span><span>Disable</span></button>
                </div>
            </div>
            <div class="eco-card" style="background:#0f172a;border:1px solid #334155;border-radius:8px;padding:12px 14px;display:flex;flex-direction:column;justify-content:space-between;gap:8px;">
                <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;">
                    <div style="display:flex;align-items:center;gap:8px;min-width:0;">
                        <span style="font-size:18px;flex-shrink:0;">📺</span>
                        <div style="min-width:0;">
                            <div style="font-size:13px;font-weight:600;color:#f8fafc;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">Sonarr</div>
                            <div style="font-size:11px;color:#64748b;">Acquisition</div>
                        </div>
                    </div>
                    <span style="background:#064e3b;border:1px solid #059669;color:#10b981;font-size:11px;font-weight:600;padding:2px 8px;border-radius:9999px;white-space:nowrap;flex-shrink:0;">Online</span>
                </div>
                <div style="font-size:11px;color:#94a3b8;margin-top:2px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="48 Series Monitored">48 Series Monitored</div>
            </div>
            <div class="eco-card" style="background:#0f172a;border:1px solid #334155;border-radius:8px;padding:12px 14px;display:flex;flex-direction:column;justify-content:space-between;gap:8px;">
                <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;">
                    <div style="display:flex;align-items:center;gap:8px;min-width:0;">
                        <span style="font-size:18px;flex-shrink:0;">🍿</span>
                        <div style="min-width:0;">
                            <div style="font-size:13px;font-weight:600;color:#f8fafc;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">Radarr</div>
                            <div style="font-size:11px;color:#64748b;">Acquisition</div>
                        </div>
                    </div>
                    <span style="background:#064e3b;border:1px solid #059669;color:#10b981;font-size:11px;font-weight:600;padding:2px 8px;border-radius:9999px;white-space:nowrap;flex-shrink:0;">Online</span>
                </div>
                <div style="font-size:11px;color:#94a3b8;margin-top:2px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="215 Movies Monitored">215 Movies Monitored</div>
            </div>
        </div>
    </div>
    """

    simkl_card_html = """
    <div class="card">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px;flex-wrap:wrap;gap:8px;">
            <h3 style="margin:0;display:flex;align-items:center;gap:8px;">
                <span>🌐</span> Multi-Tracker Hub &bull; Cloud Synchronization
            </h3>
            <div style="display:flex;align-items:center;gap:8px;">
                <span style="background:#0f172a;border:1px solid #334155;color:#10b981;padding:4px 10px;border-radius:6px;font-size:12px;font-weight:600;display:inline-flex;align-items:center;gap:6px;">
                    <span style="width:7px;height:7px;border-radius:50%;background:#10b981;display:inline-block;"></span>
                    6/6 Trackers Active
                </span>
            </div>
        </div>
        <p style="color:#94a3b8;font-size:13px;margin-bottom:14px;line-height:1.5;">
            Broadcast playback scrobbles, ratings, and diary entries across universal trackers,
            dedicated anime services, and social film diaries in real time.
        </p>
        <div style="display:flex;gap:6px;margin-bottom:14px;flex-wrap:wrap;">
            <button
                class="btn-sm hub-cat-tab"
                onclick="filterHubTrackers('all', this)"
                style="background:#0284c7;border:1px solid #0284c7;color:#fff;font-weight:600;
                       padding:5px 12px;font-size:12px;border-radius:6px;cursor:pointer;"
            >All Trackers (6)</button>
            <button class="btn-sm hub-cat-tab" onclick="filterHubTrackers('universal', this)" style="background:#1e293b;border:1px solid #334155;color:#cbd5e1;padding:5px 12px;font-size:12px;border-radius:6px;cursor:pointer;">Universal (3)</button>
            <button
                class="btn-sm hub-cat-tab"
                onclick="filterHubTrackers('anime', this)"
                style="background:#1e293b;border:1px solid #334155;color:#cbd5e1;
                       padding:5px 12px;font-size:12px;border-radius:6px;cursor:pointer;"
            >Anime (2)</button>
            <button
                class="btn-sm hub-cat-tab"
                onclick="filterHubTrackers('social_diary', this)"
                style="background:#1e293b;border:1px solid #334155;color:#cbd5e1;
                       padding:5px 12px;font-size:12px;border-radius:6px;cursor:pointer;"
            >Social Diaries (1)</button>
        </div>
        <div id="hub-trackers-grid" style="display:grid;grid-template-columns:repeat(auto-fit, minmax(260px, 1fr));gap:10px;margin-bottom:14px;">
            <div class="hub-tracker-item" data-cat="universal" style="display:flex;flex-direction:column;justify-content:space-between;background:#0f172a;border:1px solid #334155;border-radius:8px;padding:12px 14px;gap:10px;">
                <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:8px;">
                    <div style="display:flex;align-items:center;gap:10px;min-width:0;">
                        <span style="font-size:18px;flex-shrink:0;">🔴</span>
                        <div style="min-width:0;">
                            <div style="font-size:13px;font-weight:600;color:var(--text-main);">Trakt.tv</div>
                            <div style="font-size:11px;color:var(--text-muted);">Universal &bull; Movies &amp; Shows</div>
                        </div>
                    </div>
                    <button onclick="openSettingsModal('trackers', 'trakt')" class="btn-sm" style="background:#1e293b;border:1px solid #475569;color:#f87171;padding:2px 7px;font-size:11px;border-radius:4px;cursor:pointer;flex-shrink:0;" title="Trakt.tv Settings">⚙️</button>
                </div>
                <div style="display:flex;align-items:center;flex-wrap:wrap;gap:6px;">
                    <span style="background:#064e3b;border:1px solid #059669;color:#a7f3d0;padding:2px 8px;border-radius:4px;font-size:11px;font-weight:600;">● Active (@demo_viewer)</span>
                </div>
            </div>
            <div class="hub-tracker-item" data-cat="universal" style="display:flex;flex-direction:column;justify-content:space-between;background:#0f172a;border:1px solid #334155;border-radius:8px;padding:12px 14px;gap:10px;">
                <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:8px;">
                    <div style="display:flex;align-items:center;gap:10px;min-width:0;">
                        <span style="font-size:18px;flex-shrink:0;">🔵</span>
                        <div style="min-width:0;">
                            <div style="font-size:13px;font-weight:600;color:var(--text-main);">Simkl</div>
                            <div style="font-size:11px;color:var(--text-muted);">Universal &bull; Movies, Shows, Anime</div>
                        </div>
                    </div>
                    <button onclick="openSettingsModal('trackers', 'simkl')" class="btn-sm" style="background:#1e293b;border:1px solid #475569;color:#38bdf8;padding:2px 7px;font-size:11px;border-radius:4px;cursor:pointer;flex-shrink:0;" title="Simkl Settings">⚙️</button>
                </div>
                <div style="display:flex;align-items:center;flex-wrap:wrap;gap:6px;">
                    <span style="background:#064e3b;border:1px solid #059669;color:#a7f3d0;padding:2px 8px;border-radius:4px;font-size:11px;font-weight:600;">● Active (@demo_viewer)</span>
                </div>
            </div>
            <div class="hub-tracker-item" data-cat="universal" style="display:flex;flex-direction:column;justify-content:space-between;background:#0f172a;border:1px solid #334155;border-radius:8px;padding:12px 14px;gap:10px;">
                <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:8px;">
                    <div style="display:flex;align-items:center;gap:10px;min-width:0;">
                        <span style="font-size:18px;flex-shrink:0;">🟡</span>
                        <div style="min-width:0;">
                            <div style="font-size:13px;font-weight:600;color:var(--text-main);">TMDb</div>
                            <div style="font-size:11px;color:var(--text-muted);">Universal &bull; Watchlist &amp; Ratings</div>
                        </div>
                    </div>
                    <button onclick="openSettingsModal('trackers', 'tmdb')" class="btn-sm" style="background:#1e293b;border:1px solid #475569;color:#eab308;padding:2px 7px;font-size:11px;border-radius:4px;cursor:pointer;flex-shrink:0;" title="TMDb Settings">⚙️</button>
                </div>
                <div style="display:flex;align-items:center;flex-wrap:wrap;gap:6px;">
                    <span style="background:#064e3b;border:1px solid #059669;color:#a7f3d0;padding:2px 8px;border-radius:4px;font-size:11px;font-weight:600;">● Active (@demo_cinephile)</span>
                </div>
            </div>
            <div class="hub-tracker-item" data-cat="anime" style="display:flex;flex-direction:column;justify-content:space-between;background:#0f172a;border:1px solid #334155;border-radius:8px;padding:12px 14px;gap:10px;">
                <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:8px;">
                    <div style="display:flex;align-items:center;gap:10px;min-width:0;">
                        <span style="font-size:18px;flex-shrink:0;">🔷</span>
                        <div style="min-width:0;">
                            <div style="font-size:13px;font-weight:600;color:var(--text-main);">AniList</div>
                            <div style="font-size:11px;color:var(--text-muted);">Anime &bull; Episodes &amp; Ratings</div>
                        </div>
                    </div>
                    <button onclick="openSettingsModal('trackers', 'anilist')" class="btn-sm" style="background:#1e293b;border:1px solid #475569;color:#60a5fa;padding:2px 7px;font-size:11px;border-radius:4px;cursor:pointer;flex-shrink:0;" title="AniList Settings">⚙️</button>
                </div>
                <div style="display:flex;align-items:center;flex-wrap:wrap;gap:6px;">
                    <span style="background:#064e3b;border:1px solid #059669;color:#a7f3d0;padding:2px 8px;border-radius:4px;font-size:11px;font-weight:600;">● Active (@demo_otaku)</span>
                </div>
            </div>
            <div class="hub-tracker-item" data-cat="anime" style="display:flex;flex-direction:column;justify-content:space-between;background:#0f172a;border:1px solid #334155;border-radius:8px;padding:12px 14px;gap:10px;">
                <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:8px;">
                    <div style="display:flex;align-items:center;gap:10px;min-width:0;">
                        <span style="font-size:18px;flex-shrink:0;">🟦</span>
                        <div style="min-width:0;">
                            <div style="font-size:13px;font-weight:600;color:var(--text-main);">MyAnimeList</div>
                            <div style="font-size:11px;color:var(--text-muted);">Anime &bull; Episodes &amp; Ratings</div>
                        </div>
                    </div>
                    <button onclick="openSettingsModal('trackers', 'myanimelist')" class="btn-sm" style="background:#1e293b;border:1px solid #475569;color:#818cf8;padding:2px 7px;font-size:11px;border-radius:4px;cursor:pointer;flex-shrink:0;" title="MyAnimeList Settings">⚙️</button>
                </div>
                <div style="display:flex;align-items:center;flex-wrap:wrap;gap:6px;">
                    <span style="background:#064e3b;border:1px solid #059669;color:#a7f3d0;padding:2px 8px;border-radius:4px;font-size:11px;font-weight:600;">● Active (@demo_otaku)</span>
                </div>
            </div>
            <div class="hub-tracker-item" data-cat="social_diary" style="display:flex;flex-direction:column;justify-content:space-between;background:#0f172a;border:1px solid #334155;border-radius:8px;padding:12px 14px;gap:10px;">
                <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:8px;">
                    <div style="display:flex;align-items:center;gap:10px;min-width:0;">
                        <span style="font-size:18px;flex-shrink:0;">🟢</span>
                        <div style="min-width:0;">
                            <div style="font-size:13px;font-weight:600;color:var(--text-main);">Letterboxd</div>
                            <div style="font-size:11px;color:var(--text-muted);">Social Diary &bull; Film Diary &amp; CSV</div>
                        </div>
                    </div>
                    <button onclick="openSettingsModal('trackers', 'letterboxd')" class="btn-sm" style="background:#1e293b;border:1px solid #475569;color:#34d399;padding:2px 7px;font-size:11px;border-radius:4px;cursor:pointer;flex-shrink:0;" title="Letterboxd Settings">⚙️</button>
                </div>
                <div style="display:flex;align-items:center;flex-wrap:wrap;gap:6px;">
                    <span style="background:#064e3b;border:1px solid #059669;color:#a7f3d0;padding:2px 8px;border-radius:4px;font-size:11px;font-weight:600;">● Active (@demo_critic)</span>
                </div>
            </div>
        </div>
        <div style="background:#0f172a;border:1px solid #334155;border-radius:8px;padding:12px 14px;display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px;">
            <div style="font-size:12px;color:#cbd5e1;display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
                <span>Active Trackers: <strong>6/6 Connected</strong></span>
                <span style="color:#64748b;">&bull;</span>
                <span>Anime Tracking Engine: <strong>Auto-Detect Active</strong></span>
                <span style="color:#64748b;">&bull;</span>
                <span>Cross-Tracker Sync: <strong>Ready</strong></span>
            </div>
            <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
                <button onclick="openManualScrobbleModal()" class="btn-sm" style="background:#2563eb;color:#fff;font-weight:600;padding:6px 12px;font-size:12px;cursor:pointer;display:inline-flex;align-items:center;gap:4px;white-space:nowrap;">🍿 Quick Scrobble</button>
                <button onclick="openCrossSyncModal(true)" class="btn-sm" style="background:#0284c7;color:#fff;font-weight:600;padding:6px 12px;font-size:12px;cursor:pointer;display:inline-flex;align-items:center;gap:4px;white-space:nowrap;">🔄 Reconcile Trakt &amp; Simkl</button>
                <button onclick="openSettingsModal('trackers')" class="btn-sm" style="background:#0284c7;color:#fff;font-weight:600;padding:6px 14px;font-size:12px;display:inline-flex;align-items:center;gap:5px;white-space:nowrap;cursor:pointer;">⚙️ Configure Trackers</button>
                <a href="#letterboxd-csv" onclick="alert('In real mode, this downloads your persistent Letterboxd Diary CSV formatted to Letterboxd import specifications.');return false;" class="btn-sm" style="background:#1e293b;border:1px solid #334155;color:#34d399;text-decoration:none;padding:6px 12px;font-size:12px;display:inline-flex;align-items:center;gap:4px;white-space:nowrap;">📥 Letterboxd CSV</a>
                <div style="display:inline-flex;gap:4px;align-items:center;flex-wrap:wrap;">
                    <a href="/auth" class="btn-sm" style="background:#1e293b;border:1px solid #334155;color:#f87171;text-decoration:none;padding:6px 10px;font-size:11px;display:inline-flex;align-items:center;gap:3px;white-space:nowrap;" title="Trakt Auth Portal">Trakt ↗</a>
                    <button onclick="openSimklModal()" class="btn-sm" style="background:#1e293b;border:1px solid #334155;color:#38bdf8;padding:6px 10px;font-size:11px;display:inline-flex;align-items:center;gap:3px;white-space:nowrap;cursor:pointer;" title="Simkl Modal">Simkl PIN</button>
                    <button onclick="openAnilistModal()" class="btn-sm" style="background:#1e293b;border:1px solid #334155;color:#60a5fa;padding:6px 10px;font-size:11px;display:inline-flex;align-items:center;gap:3px;white-space:nowrap;cursor:pointer;" title="AniList Auth Modal">AniList ↗</button>
                    <button onclick="openMalModal()" class="btn-sm" style="background:#1e293b;border:1px solid #334155;color:#818cf8;padding:6px 10px;font-size:11px;display:inline-flex;align-items:center;gap:3px;white-space:nowrap;cursor:pointer;" title="MyAnimeList Auth Modal">MAL ↗</button>
                </div>
            </div>
        </div>
    </div>
    """

    anime_card_html = ""

    arr_bridge_card_html = """
    <div class="card">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px;flex-wrap:wrap;gap:8px;">
            <h3 style="margin:0;display:flex;align-items:center;gap:8px;">
                <span>🎬</span> Content Bridge & *Arr Watchlist Automation
            </h3>
            <div style="display:flex;align-items:center;gap:8px;">
                <span style="background:#064e3b;border:1px solid #059669;color:#a7f3d0;padding:2px 8px;border-radius:4px;font-size:11px;font-weight:600;">Auto-Add: Every 30m</span>
            </div>
        </div>
        <p style="color:#94a3b8;font-size:13px;margin-bottom:16px;line-height:1.5;">
            Automatically monitors your Trakt Watchlist, checks library duplicates, and acquires new movies and shows into Radarr and Sonarr with automatic search and notification dispatch.
        </p>
        <div style="background:#0f172a;border:1px solid #334155;border-radius:8px;padding:14px;display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px;">
            <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
                <span style="background:#0f172a;border:1px solid #334155;color:#f8fafc;padding:3px 9px;border-radius:6px;font-size:12px;display:inline-flex;align-items:center;gap:6px;">
                    <span style="color:#38bdf8;">📺 Sonarr</span><span style="color:#10b981;font-weight:600;">48 Series</span>
                </span>
                <span style="background:#0f172a;border:1px solid #334155;color:#f8fafc;padding:3px 9px;border-radius:6px;font-size:12px;display:inline-flex;align-items:center;gap:6px;">
                    <span style="color:#f59e0b;">🍿 Radarr</span><span style="color:#10b981;font-weight:600;">215 Movies</span>
                </span>
                <span style="font-size:12px;color:#94a3b8;">Search on add: <strong>Enabled</strong> &bull; Alerts: <strong>On</strong></span>
            </div>
            <div style="display:flex;gap:8px;flex-wrap:wrap;">
                <button onclick="triggerArrWatchlistSync(this)" class="btn-sm" style="background:#10b981;color:#fff;font-weight:600;display:inline-flex;align-items:center;gap:6px;padding:8px 14px;">⚡ Sync Watchlist Now</button>
                <button onclick="openArrModal()" class="btn-sm" style="background:#1e293b;border:1px solid #334155;color:#38bdf8;padding:8px 14px;display:inline-flex;align-items:center;gap:6px;">📋 View Log</button>
            </div>
        </div>
    </div>
    """

    webhook_html_section = """
    <div style="margin-top: 18px;">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;flex-wrap:wrap;gap:8px;">
            <div class="info-label">Media Server Webhook Endpoints</div>
            <div style="display:flex;gap:6px;">
                <button type="button" onclick="switchWebhookTab('plex')" id="btn-tab-plex" class="btn-sm" style="background:#2563eb;color:#fff;font-weight:600;">Plex</button>
                <button type="button" onclick="switchWebhookTab('jellyfin')" id="btn-tab-jellyfin" class="btn-sm" style="background:#1e293b;color:#94a3b8;">Jellyfin</button>
                <button type="button" onclick="switchWebhookTab('emby')" id="btn-tab-emby" class="btn-sm" style="background:#1e293b;color:#94a3b8;">Emby</button>
            </div>
        </div>
        <div class="webhook-row">
            <input type="text" readonly id="webhook-url-input" value="https://plex.example.com/webhook?token=demo_webhook_secret_xyz"
                   data-plex="https://plex.example.com/webhook?token=demo_webhook_secret_xyz"
                   data-jellyfin="https://jellyfin.example.com/webhook/jellyfin?token=demo_webhook_secret_xyz"
                   data-emby="https://emby.example.com/webhook/emby?token=demo_webhook_secret_xyz"
                   style="flex:1;background:#0f172a;border:1px solid #334155;border-radius:8px;padding:10px 14px;color:#38bdf8;font-family:monospace;font-size:13px;outline:none;" />
            <button onclick="copyWebhookUrl()" id="copy-btn" class="btn-copy">
                📋 Copy URL
            </button>
        </div>
        <div id="webhook-instructions" style="font-size: 12px; color: #94a3b8; margin-top: 6px;">
            Add in Plex: <strong>Settings &rarr; Webhooks &rarr; Add Webhook</strong> &bull; Jellyfin (<code>/webhook/jellyfin</code>) &bull; Emby (<code>/webhook/emby</code>) &bull; Sonarr (<code>/sonarr</code>) &bull; Radarr (<code>/radarr</code>).
        </div>
    </div>
    """

    # Events rows & pagination metadata
    total_demo_events = len(demo_events)
    initial_page_size = 10
    total_demo_pages = (
        max(1, (total_demo_events + initial_page_size - 1) // initial_page_size) if total_demo_events > 0 else 1
    )
    demo_page_info = (
        f"Showing 1–{min(initial_page_size, total_demo_events)} of {total_demo_events} events"
        if total_demo_events > 0
        else "0 events"
    )
    demo_page_num = f"Page 1 of {total_demo_pages}"
    demo_next_disabled = "" if total_demo_pages > 1 else "disabled"

    rows = ""
    for ev in demo_events[:initial_page_size]:
        show_title = ev.get("show_title") or (ev.get("title") if ev.get("type") == "show" else None)
        if not show_title and ev.get("media_payload") and ev.get("media_payload", {}).get("media_type") == "show":
            show_title = ev["media_payload"].get("title")
        action_buttons = []
        is_cowatch = (show_title.lower() in demo_shows_lower) if show_title else False
        if show_title and not is_cowatch:
            show_esc = html.escape(show_title)
            action_buttons.append(
                f'<button data-show="{show_esc}" onclick="quickAddShow(decodeURIComponent(this.dataset.show), this)" class="btn-sm" style="padding:2px 6px;font-size:11px;background:#1e293b;border:1px solid #334155;white-space:nowrap;" title="Add show to co-watch whitelist">+ Co-Watch</button>'
            )
        if ev.get("media_payload"):
            media_enc = html.escape(json.dumps(ev["media_payload"]))
            raw_act = str(ev.get("action", "")).lower().strip()
            res_stat = str(ev.get("result_status", "")).lower().strip()
            prog_val = str(ev.get("progress", "")).strip()
            is_completion = raw_act.startswith(("mark_watched", "scrobble_stop", "collection", "rate")) or raw_act in (
                "scrobble",
                "watched",
            )
            if is_completion and res_stat != "ignored" and prog_val != "0.0%":
                cw = ev.get("cowatch_status") or {}
                if not cw.get("synced"):
                    action_buttons.append(
                        f'<button onclick="quickSyncPartner(\'{media_enc}\', this)" class="btn-sm" style="padding:2px 6px;font-size:11px;background:#701a75;color:#f5d0fe;white-space:nowrap;" title="Manually push this watch event to partner account">+ Sync Partner</button>'
                    )
                if raw_act.startswith(("mark_watched", "scrobble_stop")) or raw_act in ("scrobble", "watched"):
                    action_buttons.append(
                        f'<button onclick="quickUnscrobble(\'{media_enc}\', this)" class="btn-sm" style="padding:2px 6px;font-size:11px;background:#7f1d1d;color:#fee2e2;border:1px solid #ef4444;white-space:nowrap;" title="Unscrobble / Remove from connected trackers">🗑️ Unscrobble</button>'
                    )
        action_col = f'<td style="padding:10px 12px;white-space:nowrap;"><div style="display:inline-flex;flex-wrap:nowrap;gap:6px;align-items:center;">{"".join(action_buttons)}</div></td>'

        status_badge_html = render_status_badge(
            ev.get("action"),
            ev.get("result_status"),
            ev.get("progress", ""),
            ev.get("cowatch_status"),
        )
        tracker_badges_html = render_tracker_delivery_badges(ev.get("tracker_delivery"))

        server_raw = ev.get("server", "plex").lower()
        if server_raw == "jellyfin":
            server_badge = '<span style="background:#3b0764;color:#d8b4fe;border:1px solid #7e22ce;font-size:10px;font-weight:600;padding:1px 5px;border-radius:3px;margin-right:5px;">Jellyfin</span>'
        elif server_raw == "emby":
            server_badge = '<span style="background:#064e3b;color:#a7f3d0;border:1px solid #059669;font-size:10px;font-weight:600;padding:1px 5px;border-radius:3px;margin-right:5px;">Emby</span>'
        else:
            server_badge = '<span style="background:#1e293b;color:#94a3b8;border:1px solid #334155;font-size:10px;font-weight:600;padding:1px 5px;border-radius:3px;margin-right:5px;">Plex</span>'

        action_raw = str(ev.get("action", ""))
        progress_raw = str(ev.get("progress", "")).strip()
        clean_action = format_action_label(action_raw)
        action_disp = html.escape(clean_action)
        progress_disp = html.escape(progress_raw)
        if (
            progress_disp
            and progress_raw not in clean_action
            and "(" not in clean_action
            and clean_action.lower() not in ("collection", "ignored")
        ):
            action_text = f"{action_disp} ({progress_disp})"
        else:
            action_text = action_disp

        rows += (
            f"""
        <tr style="border-bottom: 1px solid #334155;">
            <td style="padding:10px 12px;color:#cbd5e1;font-size:13px;">{ev["timestamp"]}</td>
            <td style="padding:10px 12px;color:#f8fafc;font-weight:500;">{html.escape(ev["title"])}</td>
            <td style="padding:10px 12px;"><span style="background:#0f172a;color:#93c5fd;padding:2px 8px;border-radius:4px;font-size:12px;">{ev["type"]}</span></td>
            <td style="padding:10px 12px;color:#cbd5e1;font-size:13px;"><div style="display:inline-flex;align-items:center;">{server_badge}<span>{ev["user"]}</span></div></td>
            <td style="padding:10px 12px;"><span style="background:#0f172a;color:#e2e8f0;padding:2px 8px;border-radius:4px;font-size:12px;white-space:nowrap;">{action_text}</span></td>
            <td style="padding:10px 12px;white-space:nowrap;"><div style="display:inline-flex;align-items:center;gap:6px;white-space:nowrap;">{status_badge_html}{tracker_badges_html}</div></td>
            {action_col}
        </tr>
        """.strip()
            + "\n"
        )

    # 3. Base Template Replacements
    rendered = DASHBOARD_HTML
    replacements = {
        "{{DEMO_BANNER}}": demo_banner,
        "{{DEMO_HEADER_BTN}}": demo_header_btn,
        "{{SETTINGS_HEADER_BTN}}": demo_settings_header_btn,
        "{{DEMO_FOOTER_LINK}}": demo_footer_link,
        "{{STATUS_BADGE}}": status_badge,
        "{{ADMIN_BTN}}": admin_btn,
        "{{INCOGNITO_BTN}}": "",
        "{{FIRST_RUN_WIZARD}}": "",
        "{{ACTIVE_PLAYBACK_CARD}}": active_playback_card_html,
        "{{UP_NEXT_CARD}}": (PROJECT_ROOT / "app" / "templates" / "dashboard" / "cards" / "up_next.html").read_text(
            encoding="utf-8"
        ),
        "{{ACCOUNT_DISPLAY}}": "@demo_viewer",
        "{{TOKEN_HEALTH_CLASS}}": "healthy",
        "{{TOKEN_HEALTH_STR}}": "Healthy • Auto-renews in 84d",
        "{{ALLOWED_USERS_DISPLAY}}": "demo_viewer, demo_partner",
        "{{ALLOWED_LIBS_DISPLAY}}": "Movies, TV Shows, Anime",
        "{{SYNC_COLLECTION_DISPLAY}}": "On",
        "{{UPTIME_STR}}": "14d 8h 22m",
        "{{QUEUE_CLASS}}": "clear",
        "{{PENDING_QUEUE}}": "0",
        "{{NOTIF_SUMMARY}}": "Discord, Telegram",
        "{{STAT_TOTAL}}": str(demo_stats["total"]),
        "{{STAT_MOVIES}}": str(demo_stats["movies"]),
        "{{STAT_EPISODES}}": str(demo_stats["episodes"]),
        "{{STAT_RATINGS}}": str(demo_stats["ratings"]),
        "{{STAT_COLLECTIONS}}": str(demo_stats["collections"]),
        "{{WEBHOOK_CARD}}": webhook_html_section,
        "{{ECOSYSTEM_CARD}}": ecosystem_card_html,
        "{{SIMKL_CARD}}": simkl_card_html,
        "{{ANIME_CARD}}": anime_card_html,
        "{{ARR_BRIDGE_CARD}}": arr_bridge_card_html,
        "{{COWATCH_CARD}}": cowatch_card_html,
        "{{ANALYTICS_CARD}}": analytics_card_html,
        "{{RECONCILIATION_CARD}}": reconcile_card_html,
        "{{BACKUP_CARD}}": backup_card_html,
        "{{MANUAL_SCROBBLE_BTN}}": '<button onclick="openManualScrobbleModal()" class="btn-sm" style="background:#2563eb;color:#fff;font-weight:600;">🔍 Manual Scrobble</button>',
        "{{RETRY_QUEUE_BTN}}": "",
        "{{CLEAR_BUTTON}}": '<button onclick="clearHistory()" class="btn-sm" style="color:#f87171;">Clear</button>',
        "{{ACTIONS_HEADER}}": '<th style="min-width:220px;white-space:nowrap;">Actions</th>',
        "{{EVENT_ROWS}}": rows,
        "{{EVENTS_PAGE_INFO}}": demo_page_info,
        "{{EVENTS_PAGE_NUM}}": demo_page_num,
        "{{EVENTS_NEXT_DISABLED}}": demo_next_disabled,
        "{{IS_ADMIN_JS}}": "true",
        "{{IS_MEMBER_JS}}": "false",
        "{{ACCOUNT_USERNAME_JS}}": "null",
        "{{IS_DEMO_JS}}": "true",
        "{{APP_VERSION}}": APP_VERSION,
        "{{ROOT_PATH}}": "",
        "{{REPO_URL}}": REPO_URL,
        "{{SCROBBLE_CHECKED_TRAKT}}": "checked",
        "{{SCROBBLE_CHECKED_SIMKL}}": "checked",
        "{{SCROBBLE_CHECKED_TMDB}}": "checked",
        "{{SCROBBLE_CHECKED_ANILIST}}": "checked",
        "{{SCROBBLE_CHECKED_MAL}}": "checked",
        "{{SCROBBLE_CHECKED_LETTERBOXD}}": "checked",
        "{{SCROBBLE_CHECKED_TRAKT_JS}}": "true",
        "{{SCROBBLE_CHECKED_SIMKL_JS}}": "true",
        "{{SCROBBLE_CHECKED_TMDB_JS}}": "true",
        "{{SCROBBLE_CHECKED_ANILIST_JS}}": "true",
        "{{SCROBBLE_CHECKED_MAL_JS}}": "true",
        "{{SCROBBLE_CHECKED_LETTERBOXD_JS}}": "true",
        "{{SCROBBLE_BADGE_TRAKT}}": "",
        "{{SCROBBLE_BADGE_SIMKL}}": "",
        "{{SCROBBLE_BADGE_TMDB}}": "",
        "{{SCROBBLE_BADGE_ANILIST}}": "",
        "{{SCROBBLE_BADGE_MAL}}": "",
        "{{SCROBBLE_BADGE_LETTERBOXD}}": "",
        "{{SCROBBLE_BADGE_COWATCH}}": ' <span style="font-size:10px;color:#d8b4fe;">(@demo_partner)</span>',
    }

    for k, v in replacements.items():
        rendered = rendered.replace(k, v)
    rendered = rendered.replace("{{ROOT_PATH}}", "")

    rendered = "\n".join(line.rstrip() for line in rendered.splitlines()) + "\n"

    # Rewrite asset links to relative paths for GitHub Pages (handles subpaths and custom domains)
    rendered = rendered.replace(
        '<link rel="manifest" href="/manifest.json">', '<link rel="manifest" href="manifest.json">'
    )
    rendered = rendered.replace(
        '<link rel="stylesheet" href="/static/dashboard.css">', '<link rel="stylesheet" href="assets/dashboard.css">'
    )
    rendered = rendered.replace(
        '<link rel="stylesheet" href="/static/dashboard-theme.css">',
        '<link rel="stylesheet" href="assets/dashboard-theme.css">',
    )
    rendered = rendered.replace(
        '<script src="/static/dashboard.js"></script>', '<script src="assets/dashboard.js"></script>'
    )
    rendered = rendered.replace(
        '<link rel="apple-touch-icon" href="/static/icons/icon-192.svg">',
        '<link rel="apple-touch-icon" href="assets/icon-192.png">',
    )
    rendered = rendered.replace(
        '<link rel="icon" type="image/svg+xml" href="/static/icons/icon-192.svg">',
        '<link rel="icon" type="image/svg+xml" href="assets/icon.svg">\n    <link rel="alternate icon" type="image/png" href="assets/favicon.png">\n    <link rel="shortcut icon" href="favicon.ico">',
    )
    rendered = rendered.replace(
        '<a href="/demo" style="color:#38bdf8;text-decoration:none;font-weight:600;">Try Demo Mode &rarr;</a>',
        '<span style="color:#38bdf8;font-weight:600;">Demo Mode Active</span>',
    )

    manifest_data = {
        "name": "Omniscrobble Demo",
        "short_name": "Omniscrobble",
        "description": "Universal Media Scrobbler & Webhook Bridge Interactive Demo",
        "start_url": "./",
        "display": "standalone",
        "background_color": "#0f172a",
        "theme_color": "#0f172a",
        "icons": [
            {"src": "assets/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any maskable"},
            {"src": "assets/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"},
            {"src": "assets/icon.svg", "sizes": "any", "type": "image/svg+xml", "purpose": "any maskable"},
        ],
    }

    # 4. Inject Client-Side Mock In-Memory Interceptor
    mock_interceptor_js = f"""
    <!-- GitHub Pages Client-Side Simulation Engine -->
    <script>
    (function() {{
        const initialShows = {json.dumps(demo_shows)};
        const initialDevices = {json.dumps(demo_devices)};
        const initialEvents = {json.dumps(demo_events)};
        const initialReconciliation = {json.dumps(demo_reconciliation)};
        const initialS2SReconciliation = {json.dumps(demo_s2s_reconciliation)};
        const initialCrossDiff = {json.dumps(static_demo_mgr.get_demo_cross_tracker_diff())};
        const sonarrCatalog = {json.dumps(sonarr_catalog)};
        const demoLogs = {json.dumps(demo_logs)};
        const demoDebugWebhooks = {json.dumps(static_demo_mgr.get_demo_webhook_debug_history())};
        const demoAnalyticsSummary = {json.dumps(static_demo_mgr.get_demo_analytics_summary())};

        const clientState = {{
            watchLists: [{{ id: 'demo-watch-list', name: 'Weekend picks', items: [
                {{ id: 'demo-watch-movie', title: 'Arrival', media_type: 'movie', year: 2016, ids: {{}}, position: 0 }},
                {{ id: 'demo-watch-anime', title: 'Frieren: Beyond Journey’s End', media_type: 'anime', year: 2023, ids: {{ anilist: 154587 }}, position: 1 }}
            ] }}],
            shows: [...initialShows],
            devices: [...initialDevices],
            events: [...initialEvents],
            reconciliation: [...initialReconciliation],
            s2sReconciliation: {{}},
            reconcilePreviews: {{}},
            arrSources: [
                {{id: 'demo-trakt-watchlist', source_type: 'trakt_watchlist', name: 'Trakt Watchlist', enabled: true, tags: []}},
                {{id: 'demo-simkl-ptw', source_type: 'simkl_watchlist', name: 'Simkl Plan to Watch', enabled: true, tags: [1]}}
            ],
            matchOverrides: [
                {{id: 'demo-ov-1', match_title: 'Frieren: Beyond Journey’s End', match_year: 2023, media_type: 'episode', server_type: 'plex', hit_count: 12, ids: {{anilist: 154587, mal: 52991}}}},
                {{id: 'demo-ov-2', match_title: 'Dune: Part Two', match_year: 2024, media_type: 'movie', server_type: 'plex', hit_count: 1, ids: {{tmdb: 693134, imdb: 'tt15239678'}}}}
            ],
            crossDiff: [...initialCrossDiff],
            debugWebhooks: [...demoDebugWebhooks],
            analyticsSummary: {{...demoAnalyticsSummary}},
            movies_enabled: false,
            playback: {json.dumps(demo_playback)},
            reconcile_settings: {{
                server_type: "plex",
                plex_url: "http://<your-server-ip-or-domain>:32400",
                plex_token: "••••••••a1b2",
                masked_plex_token: "••••••••a1b2",
                has_plex_token: true,
                is_plex_token_set: true,
                jellyfin_url: "http://<your-server-ip-or-domain>:8096",
                jellyfin_token: "••••••••c3d4",
                masked_jellyfin_token: "••••••••c3d4",
                jellyfin_user_id: "demo-admin-uid",
                has_jellyfin_token: true,
                is_jellyfin_token_set: true,
                emby_url: "http://<your-server-ip-or-domain>:8096",
                emby_token: "••••••••e5f6",
                masked_emby_token: "••••••••e5f6",
                emby_user_id: "demo-admin-uid",
                has_emby_token: true,
                is_emby_token_set: true,
                has_token: true,
                is_token_set: true,
                masked_token: "••••••••a1b2",
                interval_minutes: 30,
                direction_default: "all",
                sync_ratings: true,
                sync_on_startup: true
            }},
            settings: {{
                servers: {{ plex: true, jellyfin: false, emby: false, tautulli: true }},
                multi_server_mirroring: false,
                background_cloud_sync_interval_hours: 6,
                max_event_history: 200,
                logs: {{
                    max_bytes: 5242880,
                    backup_count: 5
                }},
                session_polling: {{
                    enabled: true,
                    interval_seconds: 20,
                    servers: {{ plex: true, jellyfin: false, emby: false }}
                }},
                keep_safe: {{
                    enabled: true,
                    label: "keep",
                    source_type: "trakt_watchlist",
                    list_slug: "",
                    list_username: "",
                    mdblist_url: "",
                    sync_time: "02:45",
                    sync_timezone: "UTC"
                }},
                primary_tracker: "auto",
                post_watch_hygiene: {{
                    unmonitor_radarr_on_watch: false,
                    unmonitor_sonarr_ended_on_watch: false,
                    radarr_watched_tag: "",
                    sonarr_watched_tag: ""
                }},
                trackers: {{ trakt: true, simkl: true, anilist: true, mal: true, tmdb: true, letterboxd: true }},
                tracker_states: {{
                    trakt: 'active', simkl: 'active', anilist: 'active', mal: 'active',
                    tmdb: 'unconfigured', letterboxd: 'active'
                }},
                letterboxd_local_diary: true,
                credentials: {{
                    simkl: {{ client_id: "demo_simkl_id", client_secret: "••••••••s1m1", masked_client_secret: "••••••••s1m1", has_credentials: true }},
                    anilist: {{ access_token: "••••••••an1l", masked_access_token: "••••••••an1l", has_credentials: true }},
                    mal: {{ client_id: "demo_mal_id", client_secret: "••••••••mal1", masked_client_secret: "••••••••mal1", access_token: "••••••••tokn", masked_access_token: "••••••••tokn", has_credentials: true }},
                    trakt: {{ client_id: "demo_trakt_id", has_credentials: true }}
                }},
                reconciliation: {{
                    server_type: "plex",
                    plex_url: "http://<your-server-ip-or-domain>:32400",
                    plex_token: "••••••••a1b2",
                    masked_plex_token: "••••••••a1b2",
                    has_plex_token: true,
                    is_plex_token_set: true,
                    jellyfin_url: "http://<your-server-ip-or-domain>:8096",
                    jellyfin_token: "••••••••c3d4",
                    masked_jellyfin_token: "••••••••c3d4",
                    jellyfin_user_id: "demo-admin-uid",
                    has_jellyfin_token: true,
                    is_jellyfin_token_set: true,
                    emby_url: "http://<your-server-ip-or-domain>:8096",
                    emby_token: "••••••••e5f6",
                    masked_emby_token: "••••••••e5f6",
                    emby_user_id: "demo-admin-uid",
                    has_emby_token: true,
                    is_emby_token_set: true,
                    interval_minutes: 30,
                    direction_default: "all",
                    sync_ratings: true,
                    sync_on_startup: true
                }},
                arr: {{
                    sonarr_url: "http://<your-server-ip-or-domain>:8989",
                    sonarr_api_key: "••••••••snrr",
                    masked_sonarr_key: "••••••••snrr",
                    has_sonarr_key: true,
                    radarr_url: "http://<your-server-ip-or-domain>:7878",
                    radarr_api_key: "••••••••rdrr",
                    masked_radarr_key: "••••••••rdrr",
                    has_radarr_key: true,
                    overseerr_url: "http://<your-server-ip-or-domain>:5055",
                    overseerr_api_key: "••••••••ovsr",
                    masked_overseerr_key: "••••••••ovsr",
                    has_overseerr_key: true,
                    overseerr_enabled: false,
                    auto_add_watchlist: false,
                    search_on_add: true,
                    watchlist_interval_seconds: 1800,
                    watch_lists_auto_remove_on_finish: true,
                    watch_lists_auto_remove_on_arr_delete: true
                }},
                notifications: {{
                    discord_webhook_url: "••••••••dcrd",
                    telegram_bot_token: "••••••••tele",
                    telegram_chat_id: "-1001234567890",
                    ntfy_url: "https://ntfy.sh/demo-omniscrobble-alerts",
                    ntfy_auth_token: "••••••••auth",
                    pushover_user_key: "••••••••push",
                    pushover_api_token: "••••••••tokn",
                    notify_on_scrobble: true,
                    notify_on_rate: true,
                    notify_on_collection: true,
                    notify_on_failure: true,
                    notify_on_queue_stalled: true,
                    notify_on_token_expiry: true,
                    notify_on_upcoming_drops: false,
                    queue_stalled_pending_minutes: 120,
                    queue_safety_check_time: "03:00",
                    queue_safety_check_timezone: "UTC"
                }},
                backup_schedule: {{
                    enabled: false,
                    interval_hours: 24
                }},
                rules: {{
                    scrobble_threshold: 80,
                    movie_scrobble_threshold: 90,
                    min_duration_seconds: 300,
                    apply_min_duration_to_episodes: false,
                    ignore_libraries: ["Home Videos", "Trailers"],
                    ignore_path_patterns: ["/extras/", "\\\\.sample\\\\."]
                }}
            }}
        }};

        const origFetch = window.fetch;
        window.fetch = async function(resource, init = {{}}) {{
            const urlStr = typeof resource === 'string' ? resource : resource.url;
            const url = new URL(urlStr, window.location.href);
            const path = url.pathname;
            const method = (init.method || 'GET').toUpperCase();

            // Intercept manifest.json and static icon requests
            if (path.endsWith('/manifest.json')) {{
                return new Response({json.dumps(json.dumps(manifest_data))}, {{
                    status: 200,
                    headers: {{ 'Content-Type': 'application/manifest+json' }}
                }});
            }}
            if (path.endsWith('/static/icons/icon-192.svg') || path.endsWith('/static/icons/icon-512.svg')) {{
                return new Response({json.dumps(OMNISCROBBLE_ICON_SVG)}, {{
                    status: 200,
                    headers: {{ 'Content-Type': 'image/svg+xml' }}
                }});
            }}

            // If not /api/, let it pass through
            if (!path.includes('/api/')) {{
                return origFetch(resource, init);
            }}

            // Simulated network latency
            await new Promise(r => setTimeout(r, 60));

            const jsonResp = (data, status = 200) => {{
                return new Response(JSON.stringify(data), {{
                    status: status,
                    headers: {{ 'Content-Type': 'application/json' }}
                }});
            }};

            // Personal watch-list workspace (in-memory demo only)
            if (path.startsWith('/api/watch-lists')) {{
                if (path.endsWith('/anime-search')) return jsonResp({{ match: {{ title: 'Frieren: Beyond Journey’s End', media_type: 'anime', year: 2023, ids: {{ anilist: 154587 }} }} }});
                if (path.endsWith('/export')) {{
                    const text = '# Omniscrobble Watch Lists v1\\n' + clientState.watchLists.map(list => `## ${{list.name}}\\n` + list.items.map(item => `[${{item.media_type}}]\\t${{item.title}}\\t${{item.year || ''}}`).join('\\n')).join('\\n\\n');
                    return new Response(url.searchParams.get('format') === 'json' ? JSON.stringify({{version:1,lists:clientState.watchLists}}, null, 2) : text, {{status:200,headers:{{'Content-Type':url.searchParams.get('format') === 'json' ? 'application/json' : 'text/plain'}}}});
                }}
                if (path.endsWith('/import/preview')) return jsonResp({{list_count:1,item_count:1,duplicates_skipped:0}});
                if (path.endsWith('/import')) return jsonResp({{status:'ok',lists:clientState.watchLists,duplicates_skipped:0}});
                if (path === '/api/watch-lists') {{
                    if (method === 'GET') return jsonResp({{version:1,lists:clientState.watchLists,cowatch_available:true,global_defaults:{{auto_remove_on_finish:Boolean(clientState.settings.arr?.watch_lists_auto_remove_on_finish),auto_remove_on_arr_delete:Boolean(clientState.settings.arr?.watch_lists_auto_remove_on_arr_delete)}},arr_import_sources:{{sonarr:true,radarr:true}}}});
                    if (method === 'POST') {{ const body=init.body?JSON.parse(init.body):{{}}; const list={{id:'demo-'+Date.now(),name:body.name,items:[],auto_action:'manual',auto_remove_on_finish:'inherit',auto_remove_on_arr_delete:'inherit',auto_add_from_arr:'none'}}; clientState.watchLists.push(list); return jsonResp(list); }}
                }}
                const parts = path.split('/').filter(Boolean), listId = parts[2], list = clientState.watchLists.find(entry => entry.id === listId);
                if (!list) return jsonResp({{detail:'Watch list not found'}},404);
                if (parts.length === 3 && method === 'PATCH') {{ const body=JSON.parse(init.body||'{{}}'); list.name=body.name; return jsonResp(list); }}
                if (parts.length === 3 && method === 'DELETE') {{ clientState.watchLists=clientState.watchLists.filter(entry=>entry.id!==listId); return jsonResp({{status:'ok'}}); }}
                if (parts[3] === 'automation' && parts.length === 4 && method === 'PUT') {{ const body=JSON.parse(init.body||'{{}}'); Object.assign(list, body); return jsonResp(list); }}
                if (parts[3] === 'import-arr' && parts.length === 4 && method === 'POST') {{ return jsonResp({{status:'ok',added_count:2,skipped_duplicates:1,skipped_watched:1,skipped_tag:0,watched_filter_applied:true,errors:[]}}); }}
                if (parts[3] === 'items' && parts.length === 4 && method === 'POST') {{ const body=JSON.parse(init.body||'{{}}'); const item={{...body,id:'demo-item-'+Date.now(),position:list.items.length,ids:body.ids||{{}}}}; list.items.push(item); return jsonResp(item); }}
                if (parts[3] === 'items' && parts[4] === 'order' && method === 'PATCH') {{ const order=JSON.parse(init.body||'{{}}').item_ids; list.items.sort((a,b)=>order.indexOf(a.id)-order.indexOf(b.id)); return jsonResp(list); }}
                if (parts[3] === 'items' && parts.length === 5 && method === 'DELETE') {{ list.items=list.items.filter(item=>item.id!==parts[4]); return jsonResp({{status:'ok'}}); }}
            }}

            if (path.includes('/api/arr/sources')) {{
                if (method === 'POST') {{
                    const body = init.body ? JSON.parse(init.body) : {{}};
                    const src = {{ id: 'demo-src-' + Date.now(), source_type: body.source_type || 'trakt_watchlist', name: body.name || 'Demo Source', list_slug: body.list_slug || '', url: body.url || '', root_folder: body.root_folder || null, quality_profile_id: body.quality_profile_id || null, enabled: body.enabled !== false, tags: Array.isArray(body.tags) ? body.tags : [] }};
                    clientState.arrSources.push(src);
                    return jsonResp({{ status: 'ok', source: src, sources: clientState.arrSources }});
                }}
                if (method === 'DELETE') {{
                    const sourceId = decodeURIComponent(path.split('/').pop() || '');
                    clientState.arrSources = clientState.arrSources.filter(s => s.id !== sourceId);
                    return jsonResp({{ status: 'ok', sources: clientState.arrSources }});
                }}
                return jsonResp({{ sources: clientState.arrSources }});
            }}

            if (path.endsWith('/api/letterboxd/import-preview') && method === 'POST') {{
                return jsonResp({{ parsed: 2, to_import: 2, duplicates: 0, excluded_privacy: 0, sample: [] }});
            }}

            if (path.endsWith('/api/letterboxd/import') && method === 'POST') {{
                return jsonResp({{ status: 'ok', parsed: 2, imported: 2, duplicates: 0, excluded_privacy: 0, diary_count: 2 }});
            }}

            if (path.endsWith('/api/onboarding/status')) {{
                return jsonResp({{
                    needs_setup: false,
                    steps: {{ server_ready: true, tracker_ready: true, webhook_tested: true }},
                    enabled_servers: ['plex'],
                    primary_tracker: 'trakt',
                }});
            }}

            if (path.endsWith('/api/analytics/wrapped')) {{
                const period = url.searchParams.get('period') === 'year' ? 'year' : 'month';
                const scale = period === 'year' ? 12 : 1;
                return jsonResp({{
                    period,
                    label: period === 'year' ? '2026' : 'December 2026',
                    start_date: period === 'year' ? '2026-01-01' : '2026-12-01',
                    end_date: '2026-12-31',
                    profile: null,
                    total_scrobbles: 24 * scale,
                    movies_watched: 6 * scale,
                    episodes_watched: 18 * scale,
                    ratings_count: 4 * scale,
                    watch_time_hours: 25 * scale,
                    watch_time_formatted: `${{25 * scale}}h 0m`,
                    cowatch_ratio_pct: 38,
                    solo_hours: +(15.5 * scale).toFixed(1),
                    cowatch_hours: +(9.5 * scale).toFixed(1),
                    top_movies: [{{ title: 'Dune: Part Two', count: 1 }}, {{ title: 'Oppenheimer', count: 1 }}],
                    top_shows: [{{ title: 'Severance', count: 6 }}, {{ title: 'Quantum Leap', count: 5 }}],
                    top_server: 'Plex',
                    peak_day_of_week: 'Saturday',
                    peak_hour: 21,
                    longest_streak_days: 4,
                }});
            }}

            if (path.endsWith('/api/diagnostics/self-test') && method === 'POST') {{
                const names = ['jellyfin', 'emby', 'anilist', 'mal', 'tmdb', 'letterboxd'];
                return jsonResp({{
                    checked_at: new Date().toISOString(),
                    target: 'all',
                    summary: {{ verified_ready: names.length, partial: 0, not_configured: 0, failed: 0 }},
                    results: names.map(name => ({{
                        integration: name,
                        verdict: 'verified_ready',
                        checks: [
                            {{ name: 'configuration', status: 'pass', detail: 'Demo mode configured.' }},
                            {{ name: 'auth_connection', status: 'pass', detail: 'Demo connection verified.' }},
                            {{ name: 'metadata_read', status: 'pass', detail: 'Demo metadata readable.' }},
                        ],
                    }})),
                }});
            }}

            if (path.endsWith('/api/backup') && method === 'GET') {{
                return new Response(JSON.stringify({{ demo: true }}), {{
                    status: 200,
                    headers: {{
                        'Content-Type': 'application/json',
                        'Content-Disposition': 'attachment; filename="omniscrobble-backup-demo.json"',
                    }},
                }});
            }}

            if (path.includes('/api/match-overrides')) {{
                if (method === 'DELETE') {{
                    const overrideId = decodeURIComponent(path.split('/').pop() || '');
                    clientState.matchOverrides = clientState.matchOverrides.filter(o => o.id !== overrideId);
                    return jsonResp({{ status: 'ok', overrides: clientState.matchOverrides }});
                }}
                return jsonResp({{ status: 'ok', overrides: clientState.matchOverrides }});
            }}

            if (path.endsWith('/api/keep-safe/sync')) {{
                return jsonResp({{ status: 'ok', matched: 14, added: 3, removed: 1, errors: 0 }});
            }}

            if (path.endsWith('/api/arr/config')) {{
                return jsonResp({{
                    sonarr: {{ configured: true, root_folders: [{{ path: '/tv' }}], quality_profiles: [{{ id: 1, name: 'HD-1080p' }}, {{ id: 2, name: 'Ultra-HD' }}], tags: [{{ id: 1, label: 'compact' }}], default_root: '/tv', default_profile: 1 }},
                    radarr: {{ configured: true, root_folders: [{{ path: '/movies' }}], quality_profiles: [{{ id: 1, name: 'HD-1080p' }}, {{ id: 2, name: 'Ultra-HD' }}], tags: [{{ id: 1, label: 'no-remux' }}], default_root: '/movies', default_profile: 1 }},
                    search_on_add: true,
                    co_watch_user: 'demo_partner'
                }});
            }}

            if (path.endsWith('/api/arr/add') && method === 'POST') {{
                return jsonResp({{ status: 'ok', success: true, cowatch_enrolled: false, item_id: 1, item_url: null }});
            }}

            if (path.endsWith('/api/arr/lookup')) {{
                const term = url.searchParams.get('term') || 'Sample title';
                const type = url.searchParams.get('type') === 'movie' ? 'movie' : 'series';
                return jsonResp({{configured:true,results:[{{title:term,year:type==='movie'?2024:2023,overview:'Demo catalog match',network:type==='movie'?'Studio':'Network',poster_url:null,in_library:false,payload:{{title:term,year:type==='movie'?2024:2023,tmdbId:type==='movie'?12345:undefined,tvdbId:type==='series'?54321:undefined}}}}]}});
            }}

            if (path.endsWith('/api/arr/releases/grab')) {{
                const body = init.body ? JSON.parse(init.body) : {{}};
                return jsonResp({{ status: 'ok', success: true, service: body.type === 'series' ? 'Sonarr' : 'Radarr' }});
            }}

            if (path.endsWith('/api/arr/releases')) {{
                return jsonResp({{
                    releases: [
                        {{ guid: 'demo-release-1', indexer_id: 1, indexer: 'ExampleIndexer', title: 'Sample.Title.2024.1080p.WEB-DL.DDP5.1.x264', quality: 'WEBDL-1080p', size_bytes: 4509715660, seeders: 85, leechers: 12, protocol: 'torrent', age_days: 14, custom_format_score: 100, rejected: false, rejections: [], languages: ['English'] }},
                        {{ guid: 'demo-release-2', indexer_id: 1, indexer: 'ExampleIndexer', title: 'Sample.Title.2024.2160p.REMUX.HEVC.TrueHD.7.1', quality: 'Remux-2160p', size_bytes: 34359738368, seeders: 2, leechers: 4, protocol: 'torrent', age_days: 45, custom_format_score: -50, rejected: true, rejections: ['Exceeds maximum size for profile', 'Below minimum seeders'], languages: ['English'] }},
                    ]
                }});
            }}

            if (path === '/api/cowatch') {{
                return jsonResp({{status:{{shows:clientState.shows,co_watch_user:'demo_partner',co_watch_players:[]}},configured_users:[]}});
            }}

            // 1. Playback status
            if (path.endsWith('/api/playback')) {{
                return jsonResp({{
                    active_sessions: [clientState.playback],
                    recently_finished: null
                }});
            }}

            // 2. Events list
            if (path.endsWith('/api/up-next')) {{
                return jsonResp({json.dumps(demo_up_next)});
            }}

            if (path.endsWith('/api/events')) {{
                const showsLower = (clientState.shows || []).map(s => s.toLowerCase());
                const evs = (clientState.events || []).map(ev => {{
                    const st = ev.show_title || (ev.type === 'show' ? (ev.media_payload?.title || ev.title) : null);
                    return {{
                        ...ev,
                        is_cowatch_show: st ? showsLower.includes(st.toLowerCase()) : false
                    }};
                }});
                return jsonResp({{ events: evs }});
            }}

            // 3. Clear events
            if (path.endsWith('/api/events/clear')) {{
                clientState.events = [];
                return jsonResp({{ status: 'cleared' }});
            }}

            // 4. Co-Watch Shows
            if (path.endsWith('/api/cowatch/shows')) {{
                if (method === 'POST') {{
                    const body = init.body ? JSON.parse(init.body) : {{}};
                    const show = (body.show || '').trim();
                    if (show && !clientState.shows.some(s => s.toLowerCase() === show.toLowerCase())) {{
                        clientState.shows.push(show);
                        clientState.shows.sort((a, b) => a.toLowerCase().localeCompare(b.toLowerCase()));
                    }}
                    return jsonResp({{ status: 'ok', shows: clientState.shows }});
                }}
                if (method === 'DELETE') {{
                    const show = url.searchParams.get('show') || '';
                    clientState.shows = clientState.shows.filter(s => s.toLowerCase() !== show.toLowerCase());
                    return jsonResp({{ status: 'ok', shows: clientState.shows }});
                }}
            }}

            // 4b. Co-Watch Devices
            if (path.endsWith('/api/cowatch/devices')) {{
                if (method === 'POST') {{
                    const body = init.body ? JSON.parse(init.body) : {{}};
                    const dev = (body.device || '').trim();
                    if (dev && !clientState.devices.some(d => d.toLowerCase() === dev.toLowerCase())) {{
                        clientState.devices.push(dev);
                        clientState.devices.sort((a, b) => a.toLowerCase().localeCompare(b.toLowerCase()));
                    }}
                    return jsonResp({{ status: 'ok', devices: clientState.devices }});
                }}
                if (method === 'DELETE') {{
                    const dev = url.searchParams.get('device') || '';
                    clientState.devices = clientState.devices.filter(d => d.toLowerCase() !== dev.toLowerCase());
                    return jsonResp({{ status: 'ok', devices: clientState.devices }});
                }}
            }}

            // 5. Co-Watch Settings (Toggle Movies) & Per-Session Movie Override
            if (path.endsWith('/api/cowatch/settings')) {{
                if (method === 'POST') {{
                    const body = init.body ? JSON.parse(init.body) : {{}};
                    if (body.co_watch_movies !== undefined) {{
                        clientState.movies_enabled = body.co_watch_movies;
                    }}
                    return jsonResp({{ status: 'ok', co_watch_movies: clientState.movies_enabled }});
                }}
            }}
            if (path.endsWith('/api/cowatch/session-override')) {{
                if (method === 'POST') {{
                    const body = init.body ? JSON.parse(init.body) : {{}};
                    const mode = body.mode || 'default';
                    return jsonResp({{
                        status: 'ok',
                        session_key: body.session_key || '',
                        mode: mode,
                        cowatch_override: mode === 'default' ? null : mode,
                        cowatch_effective: mode === 'include',
                    }});
                }}
            }}

            // 5b. Co-Watch Partner Trackers
            if (path.endsWith('/api/household/rules')) {{
                const demoRules = {json.dumps(static_demo_mgr.get_demo_household_rules())};
                const partnerRule = {{
                    id: 'legacy_cowatch',
                    name: 'Default Co-Watch Partner',
                    targets: ['demo_partner'],
                    devices: clientState.devices || [],
                    shows: clientState.shows || [],
                    media_types: clientState.movies_enabled ? ['episode', 'movie'] : ['episode'],
                    enabled: true,
                    source: 'legacy_cowatch',
                    read_only: true
                }};
                return jsonResp({{
                    status: 'ok',
                    rules: demoRules,
                    effective_rules: [
                        partnerRule,
                        ...demoRules.map(r => ({{ ...r, source: 'household_rule', read_only: false }}))
                    ]
                }});
            }}

            if (path.endsWith('/api/cowatch/trackers')) {{
                return jsonResp({{
                    configured: true,
                    user: 'demo_partner',
                    raw_user: 'demo_partner',
                    trackers: {{
                        trakt: {{ authenticated: true, healthy: true, days_remaining: 88, status: 'healthy', username: 'demo_partner' }},
                        simkl: {{ authenticated: true, user: 'demo_partner', account_id: 654321 }},
                        anilist: {{ authenticated: true, user: 'demo_partner', avatar: null }},
                        mal: {{ authenticated: false, user: null }}
                    }}
                }});
            }}

            // 6. Sonarr Series Search / Autocomplete
            if (path.endsWith('/api/sonarr/shows')) {{
                const q = (url.searchParams.get('q') || '').toLowerCase().trim();
                const exclude = clientState.shows.map(s => s.toLowerCase());
                let matches = sonarrCatalog.filter(s => !exclude.includes(s.title.toLowerCase()));
                if (q) {{
                    matches = matches.filter(s => s.title.toLowerCase().includes(q));
                }}
                return jsonResp({{ configured: true, shows: matches.slice(0, 8) }});
            }}

            // 7. System Logs Viewer
            if (path.endsWith('/api/logs')) {{
                const lines = parseInt(url.searchParams.get('lines')) || 50;
                return jsonResp({{
                    source: 'systemd journalctl (simulated)',
                    logs: demoLogs.slice(-lines)
                }});
            }}

            // 7b. Redacted Diagnostic Support Bundle
            if (path.endsWith('/api/diagnostics/bundle')) {{
                return new Response(JSON.stringify({json.dumps(demo_diagnostics_bundle)}, null, 2), {{
                    status: 200,
                    headers: {{
                        'Content-Type': 'application/json; charset=utf-8',
                        'Content-Disposition': 'attachment; filename="omniscrobble-diagnostics-demo.json"',
                        'Cache-Control': 'no-store'
                    }}
                }});
            }}

            // 8. Trakt Catalog Search
            if (path.endsWith('/api/search')) {{
                const q = (url.searchParams.get('query') || '').toLowerCase().trim();
                const typeFilter = (url.searchParams.get('type') || '').toLowerCase().trim();
                const catalog = [
                    {{ type: 'show', show: {{ title: 'Severance', year: 2022, overview: 'Mark leads a team of office workers whose memories have been surgically divided between their work and personal lives.', ids: {{ tmdb: 1128074 }} }} }},
                    {{ type: 'show', show: {{ title: 'Lanterns', year: 2026, overview: 'Intergalactic cops John Stewart and Hal Jordan investigate a dark mystery on Earth.', ids: {{ tmdb: 208852 }} }} }},
                    {{ type: 'movie', movie: {{ title: 'Avatar', year: 2009, runtime: 162, overview: 'A paraplegic Marine dispatched to the moon Pandora on a unique mission becomes torn between following his orders and protecting the world he feels is his home.', ids: {{ tmdb: 19995 }} }} }},
                    {{ type: 'movie', movie: {{ title: 'Avatar: The Way of Water', year: 2022, runtime: 192, overview: 'Set more than a decade after the events of the first film, learn the story of the Sully family.', ids: {{ tmdb: 76600 }} }} }},
                    {{ type: 'movie', movie: {{ title: 'Dune: Part Two', year: 2024, runtime: 166, overview: 'Paul Atreides unites with Chani and the Fremen while seeking revenge against the conspirators who destroyed his family.', ids: {{ tmdb: 693134 }} }} }},
                    {{ type: 'show', show: {{ title: 'Fallout', year: 2024, overview: 'In a future post-apocalyptic Los Angeles, citizens must live in underground bunkers to protect themselves from radiation and mutants.', ids: {{ tmdb: 106379 }} }} }},
                    {{ type: 'show', show: {{ title: 'Yellowstone', year: 2018, overview: 'A ranching family in Montana faces off against others encroaching on their land.', ids: {{ tmdb: 73586 }} }} }}
                ];
                let results = catalog.filter(c => {{
                    const itemType = c.type;
                    if (typeFilter && typeFilter !== 'all') {{
                        if (typeFilter === 'movie' && itemType !== 'movie') return false;
                        if (typeFilter === 'show' && itemType !== 'show') return false;
                    }}
                    const title = (c.show ? c.show.title : c.movie.title).toLowerCase();
                    return !q || title.includes(q);
                }});
                if (!results.length && q) {{
                    const titleCased = q.charAt(0).toUpperCase() + q.slice(1);
                    const mockType = typeFilter === 'movie' ? 'movie' : 'show';
                    if (mockType === 'movie') {{
                        results = [{{ type: 'movie', movie: {{ title: titleCased, year: 2025, runtime: 110, overview: 'Simulated Trakt search result.', ids: {{ tmdb: 100000 }} }} }}];
                    }} else {{
                        results = [{{ type: 'show', show: {{ title: titleCased, year: 2025, overview: 'Simulated Trakt search result.', ids: {{ tmdb: 100000 }} }} }}];
                    }}
                }}
                return jsonResp({{ results: results }});
            }}

            // 8b. Manual Playback Lifecycle Controls
            if (path.endsWith('/api/scrobble/manual/pause')) {{
                if (clientState.playback && clientState.playback.is_manual) {{
                    clientState.playback.state = 'paused';
                    clientState.playback.manual_status = 'paused';
                }}
                return jsonResp({{ status: 'paused', manual_status: 'paused' }});
            }}
            if (path.endsWith('/api/scrobble/manual/resume')) {{
                if (clientState.playback && clientState.playback.is_manual) {{
                    clientState.playback.state = 'playing';
                    clientState.playback.manual_status = 'playing';
                }}
                return jsonResp({{ status: 'resumed', manual_status: 'playing' }});
            }}
            if (path.endsWith('/api/scrobble/manual/cancel')) {{
                clientState.playback = null;
                return jsonResp({{ status: 'cancelled', manual_status: 'cancelled' }});
            }}
            if (path.endsWith('/api/scrobble/manual/finish')) {{
                clientState.playback = null;
                return jsonResp({{ status: 'success', manual_status: 'delivered' }});
            }}

            // 9. Manual Scrobble
            if (path.endsWith('/api/scrobble/manual')) {{
                const body = init.body ? JSON.parse(init.body) : {{}};
                const media = body.media || {{}};
                const action = body.action || "watched";
                const isEpisode = media.media_type === 'episode';
                const showTitle = media.show_title || (isEpisode ? media.title : null);
                const titleStr = isEpisode ? `${{showTitle}} S${{String(media.season || 1).padStart(2, '0')}}E${{String(media.episode || 1).padStart(2, '0')}}` : (media.title || 'Movie');
                const isCowatch = Boolean(body.cowatch);
                const isStart = action === "start";
                const mode = body.manual_mode || "start_only";
                const runtimeMs = body.duration_ms || (body.duration_minutes ? Math.round(Number(body.duration_minutes) * 60000) : null);

                if (isStart) {{
                    clientState.playback = {{
                        key: "demo-manual-session",
                        generation: "demo-manual-gen",
                        is_manual: true,
                        manual_mode: mode,
                        manual_status: "playing",
                        runtime_ms: runtimeMs,
                        elapsed_ms: 0,
                        threshold_percent: 90,
                        selected_trackers: body.trackers || ["trakt", "simkl"],
                        cowatch_intended: isCowatch,
                        title: titleStr,
                        year: media.year || 2024,
                        media_type: media.media_type || 'movie',
                        progress: mode === 'timed' ? 0.0 : 1.0,
                        progress_available: mode === 'timed',
                        progress_estimated: mode === 'timed',
                        state: "playing",
                        username: "demo_viewer",
                        player: "Web Dashboard",
                        device: "",
                        remaining_str: mode === 'timed' ? "Starting" : "Start-only (manual finish)",
                        started_at: Math.floor(Date.now() / 1000),
                        trakt_url: "https://trakt.tv/search/tmdb/" + ((media.ids && media.ids.tmdb) || 0) + "?id_type=movie"
                    }};
                }}

                if (body.source_event_id) {{
                    const targetId = String(body.source_event_id);
                    const existing = clientState.events.find((ev) => String(ev.event_id || '') === targetId);
                    if (existing) {{
                        existing.tracker_delivery = existing.tracker_delivery || {{}};
                        for (const trk of (body.trackers || ['trakt', 'simkl'])) {{
                            existing.tracker_delivery[trk] = 'success';
                        }}
                        existing.delivery_status = 'success';
                        existing.result_status = 'ok';
                        return jsonResp({{
                            status: 'success',
                            action: action,
                            source_event_id: body.source_event_id,
                            source_event_updated: true,
                            result: {{ synced_trackers: body.trackers || ['trakt', 'simkl'] }}
                        }});
                    }}
                }}

                const newEvent = {{
                    timestamp: new Date().toLocaleTimeString(),
                    user: "demo_viewer",
                    event: isStart ? "media.play" : "media.scrobble",
                    action: isStart ? "manual_scrobble (1.0%)" : "manual_scrobble (100.0%)",
                    title: titleStr,
                    type: media.media_type || (isEpisode ? 'episode' : 'movie'),
                    show_title: showTitle,
                    progress: isStart ? "1.0%" : "100.0%",
                    result_status: "ok",
                    media_payload: media,
                    cowatch_status: {{
                        synced: isCowatch,
                        reason: isCowatch ? "Manual dual-sync" : "Solo",
                        target: "demo_partner"
                    }}
                }};
                clientState.events.unshift(newEvent);
                return jsonResp({{ status: 'success', action: action, manual_mode: mode, result: {{ added: {{ movies: 1, episodes: 1 }} }} }});
            }}

            // 9b. Unscrobble / Remove from History
            if (path.endsWith('/api/history/remove')) {{
                const body = init.body ? JSON.parse(init.body) : {{}};
                const media = body.media || {{}};
                const mTitle = (media.show_title || media.title || '').toLowerCase();
                clientState.events = clientState.events.filter(ev => !(ev.title || '').toLowerCase().includes(mTitle));
                return jsonResp({{
                    status: 'success',
                    message: 'Removed from history across selected trackers',
                    results: {{ trakt: {{ status: 'removed' }}, simkl: {{ status: 'removed' }} }}
                }});
            }}

            // 9c. Dynamic Service & Tracker Toggles
            if (path.endsWith('/api/settings/toggle')) {{
                const body = init.body ? JSON.parse(init.body) : {{}};
                const cat = body.category;
                const k = body.key;
                const en = Boolean(body.enabled);
                if (clientState.settings && clientState.settings[cat]) {{
                    clientState.settings[cat][k] = en;
                }}
                if (cat === 'tracker' && clientState.settings.tracker_states[k] !== 'unconfigured') {{
                    clientState.settings.trackers[k] = en;
                    clientState.settings.tracker_states[k] = en ? 'active' : 'paused';
                }}
                return jsonResp({{ status: 'ok', category: cat, key: k, enabled: en }});
            }}

            if (path.endsWith('/api/settings')) {{
                if (method === 'POST') {{
                    const body = init.body ? JSON.parse(init.body) : {{}};
                    if (body.servers) Object.assign(clientState.settings.servers, body.servers);
                    if (body.trackers) Object.assign(clientState.settings.trackers, body.trackers);
                    if (typeof body.letterboxd_local_diary === 'boolean') {{
                        clientState.settings.letterboxd_local_diary = body.letterboxd_local_diary;
                    }}
                    if (body.credentials) {{
                        for (const trk in body.credentials) {{
                            if (!clientState.settings.credentials[trk]) clientState.settings.credentials[trk] = {{}};
                            Object.assign(clientState.settings.credentials[trk], body.credentials[trk]);
                        }}
                    }}
                    const settings = clientState.settings;
                    const diaryConfigured = settings.letterboxd_local_diary
                        || Boolean(settings.credentials.letterboxd?.username);
                    settings.tracker_states.letterboxd = diaryConfigured
                        ? (settings.trackers.letterboxd ? 'active' : 'paused') : 'unconfigured';
                    if (body.reconciliation) Object.assign(clientState.settings.reconciliation, body.reconciliation);
                    if (body.arr) Object.assign(clientState.settings.arr, body.arr);
                    if (body.notifications) Object.assign(clientState.settings.notifications, body.notifications);
                    if (body.keep_safe) Object.assign(clientState.settings.keep_safe, body.keep_safe);
                    if (body.session_polling) Object.assign(clientState.settings.session_polling, body.session_polling);
                    if (body.logs) Object.assign(clientState.settings.logs, body.logs);
                    if (typeof body.multi_server_mirroring === 'boolean') clientState.settings.multi_server_mirroring = body.multi_server_mirroring;
                    if (typeof body.background_cloud_sync_interval_hours === 'number') clientState.settings.background_cloud_sync_interval_hours = body.background_cloud_sync_interval_hours;
                    if (typeof body.max_event_history === 'number') clientState.settings.max_event_history = body.max_event_history;
                    if (body.backup_schedule) Object.assign(clientState.settings.backup_schedule, body.backup_schedule);
                    if (body.rules) Object.assign(clientState.settings.rules, body.rules);
                    return jsonResp({{ status: 'success', settings: clientState.settings, ...clientState.settings }});
                }}
                return jsonResp({{ status: 'success', settings: clientState.settings, ...clientState.settings }});
            }}

            if (path.endsWith('/api/backup/snapshots')) {{
                const sched = clientState.settings.backup_schedule || {{ enabled: false, interval_hours: 24 }};
                return jsonResp({{
                    snapshots: [],
                    retention_count: 5,
                    schedule: {{
                        enabled: Boolean(sched.enabled),
                        interval_hours: sched.interval_hours || 24,
                        retention_count: 5,
                        encrypted_by_default: false,
                        last_run_at: null,
                        last_status: 'idle',
                        last_created: null,
                        last_error: null,
                        next_run_at: null
                    }}
                }});
            }}

            if (path.endsWith('/api/settings/rules')) {{
                if (method === 'POST') {{
                    const body = init.body ? JSON.parse(init.body) : {{}};
                    if (!clientState.settings.rules) clientState.settings.rules = {{}};
                    Object.assign(clientState.settings.rules, body);
                    return jsonResp({{ status: 'success', rules: clientState.settings.rules }});
                }}
                return jsonResp({{ status: 'success', rules: clientState.settings.rules || {{}} }});
            }}

            if (path.endsWith('/api/notifications/test')) {{
                const body = init.body ? JSON.parse(init.body) : {{}};
                const ch = (body.channel || 'channel').toUpperCase();
                return jsonResp({{ status: 'success', success: true, message: `Demo: ${{ch}} test notification delivered successfully!` }});
            }}

            if (path.endsWith('/api/arr/test-connection')) {{
                const body = init.body ? JSON.parse(init.body) : {{}};
                const appName = body.app === 'radarr' ? 'Radarr' : 'Sonarr';
                const appVer = body.app === 'radarr' ? '5.9.1' : '4.0.9';
                return jsonResp({{ status: 'connected', version: appVer, message: `${{appName}} v${{appVer}} reachable` }});
            }}

            if (path.endsWith('/api/watchlist') || path.endsWith('/api/cowatch/sync')) {{
                return jsonResp({{ status: 'success', result: {{ added: {{ movies: 1, episodes: 1 }} }} }});
            }}

            // 10. Queue Retry & Clear
            if (path.endsWith('/api/queue/retry') || path.endsWith('/api/queue/clear')) {{
                return jsonResp({{ status: 'ok', pending_count: 0 }});
            }}

            // 11. Synthetic Test Webhook
            if (path.endsWith('/api/test/webhook')) {{
                const body = init.body ? JSON.parse(init.body) : {{}};
                const isEpisode = body.media_type === 'episode';
                const showTitle = body.show_title || (isEpisode ? 'Synthetic Test Show' : null);
                const isCowatch = isEpisode
                    ? (showTitle && clientState.shows.some(s => s.toLowerCase() === showTitle.toLowerCase()))
                    : clientState.movies_enabled;

                const newEvent = {{
                    timestamp: new Date().toLocaleTimeString(),
                    user: "demo_viewer",
                    event: body.event || "media.scrobble",
                    action: `${{(body.event || 'media.scrobble').replace('media.', '')}} (100.0%)`,
                    title: isEpisode ? `${{showTitle}} S${{String(body.season || 1).padStart(2, '0')}}E${{String(body.episode || 1).padStart(2, '0')}}` : (body.title || 'Synthetic Movie'),
                    type: body.media_type || 'episode',
                    show_title: showTitle,
                    progress: "100.0%",
                    result_status: "ok",
                    cowatch_status: {{
                        synced: isCowatch,
                        reason: isCowatch ? "Shared show whitelist match" : "Solo show",
                        target: "demo_partner"
                    }}
                }};
                clientState.events.unshift(newEvent);

                return jsonResp({{
                    status: 'success',
                    parsed: {{
                        title: newEvent.title,
                        media_type: newEvent.type,
                        show_title: showTitle
                    }},
                    cowatch: {{
                        eligible: isCowatch,
                        reason: isCowatch ? 'Shared show whitelist match' : 'Solo show',
                        partner: 'demo_partner'
                    }},
                    result: {{ status: 'ok', mode: 'simulated' }}
                }});
            }}

            // 12. Two-Way Library Reconciliation Endpoints
            const getDemoS2SDiff = (rawSrc, rawTgt) => {{
                const valid = ['plex', 'jellyfin', 'emby'];
                const src = valid.includes(String(rawSrc || '').toLowerCase())
                    ? String(rawSrc).toLowerCase() : 'plex';
                const tgtCand = String(rawTgt || '').toLowerCase();
                const tgt = (valid.includes(tgtCand) && tgtCand !== src)
                    ? tgtCand : (src === 'jellyfin' ? 'plex' : 'jellyfin');
                const key = `${{src}}:${{tgt}}`;
                if (!clientState.s2sReconciliation[key]) {{
                    clientState.s2sReconciliation[key] = initialS2SReconciliation.map(item => {{
                        const origin = item.origin_server === 'jellyfin' ? tgt : src;
                        const dest = item.destination_server === 'jellyfin' ? tgt : src;
                        const origAction = item.action_recommended || '';
                        const action = origAction.startsWith('sync_rating_to_')
                            ? `sync_rating_to_${{dest}}` : `mark_${{dest}}_watched`;
                        return {{
                            ...item,
                            id: `s2s:${{src}}:${{tgt}}:${{item.type}}:${{origin}}:${{item.rating_key}}`,
                            server: dest,
                            source_server: src,
                            target_server: tgt,
                            origin_server: origin,
                            destination_server: dest,
                            action_recommended: action,
                        }};
                    }});
                }}
                return {{ key, src, tgt, items: clientState.s2sReconciliation[key] }};
            }};
            const reconDirMatches = (item, direction) => {{
                const dir = String(direction || 'all');
                if (dir === 'source_to_target' || dir === 'target_to_source') {{
                    return item.direction === dir;
                }}
                const action = item.action_recommended || '';
                if (dir === 'trakt_to_server' || dir === 'trakt_to_plex') {{
                    return action !== 'sync_rating_to_trakt'
                        && (action.startsWith('mark_') || action.startsWith('sync_rating_to_'));
                }}
                if (dir === 'server_to_trakt' || dir === 'plex_to_trakt') {{
                    return action === 'sync_to_trakt' || action === 'sync_rating_to_trakt';
                }}
                return true;
            }};
            if (path.endsWith('/api/sync/status')) {{
                const s = clientState.reconcile_settings;
                return jsonResp({{
                    configured: true,
                    server_type: s.server_type || 'plex',
                    plex_configured: Boolean(s.plex_url && (s.plex_token || s.has_plex_token)),
                    plex_connected: true,
                    jellyfin_configured: Boolean(s.jellyfin_url && (s.jellyfin_token || s.has_jellyfin_token)),
                    jellyfin_connected: true,
                    emby_configured: Boolean(s.emby_url && (s.emby_token || s.has_emby_token)),
                    emby_connected: true,
                    trakt_authenticated: true,
                    server_to_server_ready: true,
                    diff_count: clientState.reconciliation.length,
                    interval_minutes: s.interval_minutes,
                    sync_on_startup: s.sync_on_startup,
                    sync_ratings: s.sync_ratings
                }});
            }}
            if (path.endsWith('/api/sync/diff')) {{
                if (url.searchParams.get('mode') === 'server_to_server') {{
                    const pair = getDemoS2SDiff(
                        url.searchParams.get('source_server'),
                        url.searchParams.get('target_server')
                    );
                    return jsonResp({{ status: 'ok', diff: pair.items, count: pair.items.length }});
                }}
                return jsonResp({{
                    status: 'ok', diff: clientState.reconciliation, count: clientState.reconciliation.length
                }});
            }}
            if (path.endsWith('/api/sync/reconcile/preview')) {{
                const body = init.body ? JSON.parse(init.body) : {{}};
                const mode = body.mode === 'server_to_server' ? 'server_to_server' : 'server_to_trakt';
                const direction = body.direction || 'all';
                const selected = Array.isArray(body.item_ids) && body.item_ids.length
                    ? new Set(body.item_ids) : null;
                let sourceItems = clientState.reconciliation;
                let src = null;
                let tgt = null;
                if (mode === 'server_to_server') {{
                    const pair = getDemoS2SDiff(body.source_server, body.target_server);
                    sourceItems = pair.items;
                    src = pair.src;
                    tgt = pair.tgt;
                }}
                const items = sourceItems.filter(item =>
                    (!selected || selected.has(item.id)) && reconDirMatches(item, direction)
                );
                const actions = {{}};
                items.forEach(item => {{
                    const a = item.action_recommended || 'unknown';
                    actions[a] = (actions[a] || 0) + 1;
                }});
                const previewId = `demo-preview-${{Date.now()}}-${{Math.random().toString(36).slice(2, 8)}}`;
                clientState.reconcilePreviews[previewId] = {{
                    mode, source_server: src, target_server: tgt, items,
                }};
                return jsonResp({{
                    preview_id: previewId, mode, source_server: src, target_server: tgt,
                    direction, total: items.length, actions, items, warnings: [], unresolved: []
                }});
            }}
            if (path.endsWith('/api/sync/reconcile')) {{
                const body = init.body ? JSON.parse(init.body) : {{}};
                const savedPreview = body.preview_id
                    ? clientState.reconcilePreviews[body.preview_id] : null;
                if (savedPreview) delete clientState.reconcilePreviews[body.preview_id];
                const mode = savedPreview
                    ? savedPreview.mode
                    : (body.mode === 'server_to_server' ? 'server_to_server' : 'server_to_trakt');
                const direction = body.direction || 'all';
                let targetItems = [];
                if (mode === 'server_to_server') {{
                    const srcReq = savedPreview ? savedPreview.source_server : body.source_server;
                    const tgtReq = savedPreview ? savedPreview.target_server : body.target_server;
                    const pair = getDemoS2SDiff(srcReq, tgtReq);
                    if (savedPreview) {{
                        targetItems = savedPreview.items;
                    }} else if (body.item_ids && Array.isArray(body.item_ids)) {{
                        const sel = new Set(body.item_ids);
                        targetItems = pair.items.filter(i => sel.has(i.id) && reconDirMatches(i, direction));
                    }} else {{
                        targetItems = pair.items.filter(i => reconDirMatches(i, direction));
                    }}
                    const done = new Set(targetItems.map(i => i.id));
                    clientState.s2sReconciliation[pair.key] = pair.items.filter(i => !done.has(i.id));
                    return jsonResp({{
                        status: 'success', mode, source_server: pair.src, target_server: pair.tgt,
                        total: targetItems.length, reconciled: targetItems.length, failed: 0, items: []
                    }});
                }}
                if (savedPreview) {{
                    targetItems = savedPreview.items;
                }} else if (body.item_ids && Array.isArray(body.item_ids)) {{
                    const sel = new Set(body.item_ids);
                    targetItems = clientState.reconciliation.filter(
                        i => sel.has(i.id) && reconDirMatches(i, direction)
                    );
                }} else {{
                    targetItems = clientState.reconciliation.filter(i => reconDirMatches(i, direction));
                }}
                const done = new Set(targetItems.map(i => i.id));
                clientState.reconciliation = clientState.reconciliation.filter(i => !done.has(i.id));
                const badge = document.getElementById('reconcile-diff-badge');
                if (badge) badge.innerText = clientState.reconciliation.length;
                return jsonResp({{
                    status: 'success', mode, total: targetItems.length,
                    reconciled: targetItems.length, failed: 0, items: []
                }});
            }}
            if (path.endsWith('/api/sync/progress')) {{
                return jsonResp({{ in_progress: false, status: 'idle', total: 0, current: 0, success: 0, failed: 0 }});
            }}
            if (path.endsWith('/api/sync/background/status')) {{
                return jsonResp({{
                    last_run_timestamp: new Date(Date.now() - 7200000).toISOString(),
                    last_run_status: 'success',
                    duration_seconds: 4.12,
                    items_reconciled: 5,
                    next_scheduled_run: new Date(Date.now() + 79200000).toISOString(),
                    trigger: 'scheduled',
                    errors: [],
                    is_running: false,
                    tasks: {{
                        letterboxd_export: {{ status: 'success', file: 'letterboxd_diary.csv', bytes: 14280 }},
                        server_reconciliation: {{ status: 'success', server: 'plex', items_reconciled: 3 }},
                        cross_tracker_sync: {{ status: 'success', items_reconciled: 2 }},
                        arr_watchlist: {{ status: 'success', result: {{ added: 0, checked: 12 }} }}
                    }}
                }});
            }}
            if (path.endsWith('/api/sync/background/run')) {{
                return jsonResp({{
                    status: 'success',
                    message: 'Demo background cloud reconciliation completed successfully.',
                    last_run_timestamp: new Date().toISOString(),
                    items_reconciled: 3
                }});
            }}
            if (path.endsWith('/api/sync/settings')) {{
                if (method === 'POST') {{
                    const body = init.body ? JSON.parse(init.body) : {{}};
                    if (body.server_type !== undefined) clientState.reconcile_settings.server_type = body.server_type;
                    if (body.plex_url !== undefined) clientState.reconcile_settings.plex_url = body.plex_url;
                    if (body.jellyfin_url !== undefined) clientState.reconcile_settings.jellyfin_url = body.jellyfin_url;
                    if (body.jellyfin_user_id !== undefined) clientState.reconcile_settings.jellyfin_user_id = body.jellyfin_user_id;
                    if (body.emby_url !== undefined) clientState.reconcile_settings.emby_url = body.emby_url;
                    if (body.emby_user_id !== undefined) clientState.reconcile_settings.emby_user_id = body.emby_user_id;

                    if (body.plex_token && !body.plex_token.includes('••••')) {{
                        clientState.reconcile_settings.plex_token = '••••••••' + body.plex_token.slice(-4);
                        clientState.reconcile_settings.masked_plex_token = clientState.reconcile_settings.plex_token;
                        clientState.reconcile_settings.has_plex_token = true;
                        clientState.reconcile_settings.is_plex_token_set = true;
                    }}
                    if (body.jellyfin_token && !body.jellyfin_token.includes('••••')) {{
                        clientState.reconcile_settings.jellyfin_token = '••••••••' + body.jellyfin_token.slice(-4);
                        clientState.reconcile_settings.masked_jellyfin_token = clientState.reconcile_settings.jellyfin_token;
                        clientState.reconcile_settings.has_jellyfin_token = true;
                        clientState.reconcile_settings.is_jellyfin_token_set = true;
                    }}
                    if (body.emby_token && !body.emby_token.includes('••••')) {{
                        clientState.reconcile_settings.emby_token = '••••••••' + body.emby_token.slice(-4);
                        clientState.reconcile_settings.masked_emby_token = clientState.reconcile_settings.emby_token;
                        clientState.reconcile_settings.has_emby_token = true;
                        clientState.reconcile_settings.is_emby_token_set = true;
                    }}

                    if (body.clear_token || body.clear_plex_token) {{
                        clientState.reconcile_settings.plex_token = '';
                        clientState.reconcile_settings.masked_plex_token = '';
                        clientState.reconcile_settings.has_plex_token = false;
                        clientState.reconcile_settings.is_plex_token_set = false;
                    }}
                    if (body.clear_jellyfin_token) {{
                        clientState.reconcile_settings.jellyfin_token = '';
                        clientState.reconcile_settings.masked_jellyfin_token = '';
                        clientState.reconcile_settings.has_jellyfin_token = false;
                        clientState.reconcile_settings.is_jellyfin_token_set = false;
                    }}
                    if (body.clear_emby_token) {{
                        clientState.reconcile_settings.emby_token = '';
                        clientState.reconcile_settings.masked_emby_token = '';
                        clientState.reconcile_settings.has_emby_token = false;
                        clientState.reconcile_settings.is_emby_token_set = false;
                    }}

                    if (body.interval_minutes !== undefined) clientState.reconcile_settings.interval_minutes = body.interval_minutes;
                    if (body.direction_default !== undefined) clientState.reconcile_settings.direction_default = body.direction_default;
                    if (body.sync_ratings !== undefined) clientState.reconcile_settings.sync_ratings = body.sync_ratings;
                    if (body.sync_on_startup !== undefined) clientState.reconcile_settings.sync_on_startup = body.sync_on_startup;
                    return jsonResp({{ status: 'ok', settings: clientState.reconcile_settings }});
                }}
                return jsonResp({{ status: 'ok', settings: clientState.reconcile_settings }});
            }}
            if (path.endsWith('/api/sync/test-connection')) {{
                const body = init.body ? JSON.parse(init.body) : {{}};
                const srv = (body.server || 'plex').toLowerCase();
                if (srv === 'jellyfin') {{
                    return jsonResp({{
                        status: 'connected',
                        connected: true,
                        server_name: "Demo Jellyfin Server",
                        version: "10.9.11",
                        message: "Successfully connected to Demo Jellyfin Server (v10.9.11)"
                    }});
                }}
                if (srv === 'emby') {{
                    return jsonResp({{
                        status: 'connected',
                        connected: true,
                        server_name: "Demo Emby Server",
                        version: "4.8.8",
                        message: "Successfully connected to Demo Emby Server (v4.8.8)"
                    }});
                }}
                return jsonResp({{
                    status: 'connected',
                    connected: true,
                    server_name: "Demo Plex Home Theater",
                    version: "1.41.0.8992",
                    message: "Successfully connected to Demo Plex Home Theater (Plex Media Server v1.41.0.8992)"
                }});
            }}

            // 13. Content Bridge & *Arr Automation Endpoints
            if (path.endsWith('/api/arr/status')) {{
                return jsonResp({{
                    configured: true,
                    sonarr_configured: true,
                    sonarr_connected: true,
                    sonarr_version: "4.0.9",
                    sonarr_series_count: 48,
                    radarr_configured: true,
                    radarr_connected: true,
                    radarr_version: "5.9.1",
                    radarr_movies_count: 215,
                    auto_add_enabled: true,
                    search_on_add: true,
                    interval_seconds: 1800,
                    last_sync_time: Math.floor(Date.now() / 1000) - 900,
                    is_syncing: false,
                    last_result: {{
                        added: {{ movies: 1, shows: 1 }},
                        skipped: {{ movies: 2, shows: 2 }},
                        items: [
                            {{ title: "Gladiator II", year: 2024, type: "movie", status: "added", app: "Radarr" }},
                            {{ title: "Dune: Part Two", year: 2024, type: "movie", status: "skipped", reason: "Already in Radarr", app: "Radarr" }},
                            {{ title: "Alien: Earth", year: 2025, type: "show", status: "added", app: "Sonarr" }},
                            {{ title: "Severance", year: 2022, type: "show", status: "skipped", reason: "Already in Sonarr", app: "Sonarr" }}
                        ]
                    }}
                }});
            }}
            if (path.endsWith('/api/arr/sync')) {{
                return jsonResp({{
                    status: 'success',
                    added: {{ movies: 1, shows: 1 }},
                    skipped: {{ movies: 2, shows: 2 }},
                    items: [
                        {{ title: "Gladiator II", year: 2024, type: "movie", status: "added", app: "Radarr" }},
                        {{ title: "Dune: Part Two", year: 2024, type: "movie", status: "skipped", reason: "Already in Radarr", app: "Radarr" }},
                        {{ title: "Alien: Earth", year: 2025, type: "show", status: "added", app: "Sonarr" }},
                        {{ title: "Severance", year: 2022, type: "show", status: "skipped", reason: "Already in Sonarr", app: "Sonarr" }}
                    ]
                }});
            }}
            if (path.endsWith('/api/simkl/status')) {{
                return jsonResp({{
                    enabled: true,
                    configured: true,
                    authenticated: true,
                    user: "demo_viewer",
                    account_id: 987654,
                    timezone: "America/New_York"
                }});
            }}
            if (path.endsWith('/api/simkl/pin')) {{
                return jsonResp({{
                    user_code: "DEMO-8492",
                    verification_url: "https://simkl.com/pin?code=DEMO-8492",
                    expires_in: 900,
                    interval: 4
                }});
            }}
            if (path.endsWith('/api/simkl/poll')) {{
                return jsonResp({{
                    result: "OK",
                    access_token: "demo_simkl_access_token_xyz"
                }});
            }}
            if (path.endsWith('/api/simkl/disconnect')) {{
                return jsonResp({{
                    status: "ok",
                    message: "Simkl disconnected"
                }});
            }}
            if (path.endsWith('/api/anilist/status')) {{
                return jsonResp({{
                    status: "connected",
                    authenticated: true,
                    user: "demo_viewer",
                    avatar: "https://s4.anilist.co/file/anilistcdn/user/avatar/medium/default.png",
                    id: 1234567,
                    enabled: true,
                    configured: true
                }});
            }}
            if (path.endsWith('/api/anilist/token')) {{
                return jsonResp({{
                    status: "success",
                    user: "demo_viewer",
                    id: 1234567
                }});
            }}
            if (path.endsWith('/api/anilist/disconnect')) {{
                return jsonResp({{
                    status: "ok",
                    message: "AniList disconnected"
                }});
            }}
            if (path.endsWith('/api/mal/status')) {{
                return jsonResp({{
                    status: "connected",
                    authenticated: true,
                    user: "demo_viewer",
                    avatar: "https://myanimelist.net/images/userimages/default.jpg",
                    id: 7654321,
                    enabled: true,
                    configured: true
                }});
            }}
            if (path.endsWith('/api/mal/token')) {{
                return jsonResp({{
                    status: "success",
                    user: "demo_viewer",
                    id: 7654321
                }});
            }}
            if (path.endsWith('/api/mal/disconnect')) {{
                return jsonResp({{
                    status: "ok",
                    message: "MyAnimeList disconnected"
                }});
            }}
            if (path.endsWith('/api/anime/resolve')) {{
                const title = url.searchParams.get('title') || 'Attack on Titan';
                return jsonResp({{
                    title: title,
                    cleaned_title: title,
                    is_anime: true,
                    detection_method: "title_heuristic",
                    confidence: 0.95,
                    anilist_id: 16498,
                    mal_id: 16498,
                    romaji: "Shingeki no Kyojin",
                    english: "Attack on Titan",
                    cached: true
                }});
            }}
            if (path.endsWith('/api/ecosystem')) {{
                return jsonResp({{
                    healthy_count: 9,
                    total_count: 9,
                    servers: [
                        {{ id: "plex", name: "Plex Media Server", category: "Media Server", status: "connected", badge: "Online", version: "1.40.5", details: "Local Server (Port 32400)", icon: "plex" }},
                        {{ id: "jellyfin", name: "Jellyfin", category: "Media Server", status: "available", badge: "Ready", version: "10.9.11", details: "Webhook Ingestion Active", icon: "jellyfin" }},
                        {{ id: "emby", name: "Emby Server", category: "Media Server", status: "available", badge: "Ready", version: "4.8.8", details: "Webhook Ingestion Active", icon: "emby" }},
                        {{ id: "sonarr", name: "Sonarr", category: "Acquisition", status: "connected", badge: "Online", version: "4.0.9", details: "48 Series Monitored", icon: "sonarr" }},
                        {{ id: "radarr", name: "Radarr", category: "Acquisition", status: "connected", badge: "Online", version: "5.9.1", details: "215 Movies Monitored", icon: "radarr" }},
                        {{ id: "trakt", name: "Trakt.tv", category: "Tracker", status: "connected", badge: "Authenticated", version: "API v2", details: "Connected as @demo_viewer (84 days left)", icon: "trakt" }},
                        {{ id: "simkl", name: "Simkl", category: "Tracker", status: "connected", badge: "Active", version: "API v2", details: "Connected as @demo_viewer (Movies, Shows, Anime)", icon: "simkl" }},
                        {{ id: "anilist", name: "AniList", category: "Tracker", status: "connected", badge: "Authenticated", version: "GraphQL API", details: "Connected as @demo_viewer (Anime)", icon: "anilist" }},
                        {{ id: "myanimelist", name: "MyAnimeList", category: "Tracker", status: "connected", badge: "Authenticated", version: "REST API v2", details: "Connected as @demo_viewer (Anime)", icon: "myanimelist" }}
                    ]
                }});
            }}
            if (path.endsWith('/api/cross-sync/status')) {{
                const t2s = clientState.crossDiff.filter(d => d.direction === 'trakt_to_simkl').length;
                const s2t = clientState.crossDiff.filter(d => d.direction === 'simkl_to_trakt').length;
                return jsonResp({{
                    configured: true,
                    trakt_authenticated: true,
                    simkl_authenticated: true,
                    is_scanning: false,
                    is_syncing: false,
                    last_scan_time: Date.now() / 1000 - 300,
                    last_sync_time: Date.now() / 1000 - 1800,
                    diff_count: clientState.crossDiff.length,
                    diff_by_direction: {{
                        trakt_to_simkl: t2s,
                        simkl_to_trakt: s2t
                    }},
                    sync_progress: {{ total: clientState.crossDiff.length, current: clientState.crossDiff.length, success: clientState.crossDiff.length, failed: 0, in_progress: false, status: "idle", message: "" }}
                }});
            }}
            if (path.includes('/api/cross-sync/diff') || path.includes('/api/cross-sync/scan')) {{
                return jsonResp({{
                    status: "ok",
                    diff: clientState.crossDiff,
                    count: clientState.crossDiff.length
                }});
            }}
            if (path.endsWith('/api/cross-sync/execute')) {{
                const count = clientState.crossDiff.length;
                clientState.crossDiff = [];
                return jsonResp({{
                    status: "completed",
                    message: "Successfully synchronized " + count + " cross-tracker items (Demo Mode).",
                    progress: {{ total: count, current: count, success: count, failed: 0, in_progress: false, status: "completed", message: "Done" }}
                }});
            }}
            if (path.endsWith('/api/cross-sync/progress')) {{
                return jsonResp({{
                    total: 6,
                    current: 6,
                    success: 6,
                    failed: 0,
                    in_progress: false,
                    status: "completed",
                    message: "Sync complete!"
                }});
            }}

            // 15. Webhook Debugger & Inspector
            if (path.endsWith('/api/debug/webhooks')) {{
                if (method === 'DELETE') {{
                    clientState.debugWebhooks = [];
                    return jsonResp({{ status: 'ok', message: 'Webhook debugger buffer cleared' }});
                }}
                return jsonResp({{ webhooks: clientState.debugWebhooks || [] }});
            }}

            if (path.endsWith('/api/debug/replay')) {{
                const body = init.body ? JSON.parse(init.body) : {{}};
                return jsonResp({{
                    status: body.dispatch ? 'dispatched' : 'simulated',
                    message: body.dispatch ? 'Demo payload dispatched successfully' : 'Demo payload dry-run simulation verified',
                    parsed: {{
                        event: 'media.scrobble',
                        media_type: 'movie',
                        title: 'Demo Movie Replay',
                        year: 2026,
                        user: 'demo_viewer'
                    }}
                }});
            }}

            // 16. Personal Analytics
            if (path.endsWith('/api/analytics/summary')) {{
                return jsonResp(clientState.analyticsSummary || {{}});
            }}

            return jsonResp({{ status: 'ok', mode: 'simulated' }});
        }};
    }})();
    </script>
    """

    # Inject mock interceptor before the closing </head> or right before </script>
    if "</head>" in rendered:
        rendered = rendered.replace("</head>", f"{mock_interceptor_js}\n</head>")
    else:
        rendered = rendered.replace("</body>", f"{mock_interceptor_js}\n</body>")

    artifacts = {
        "index.html": rendered,
        "manifest.json": json.dumps(manifest_data, indent=2),
        "assets/dashboard.css": (PROJECT_ROOT / "app" / "static" / "dashboard.css").read_text(encoding="utf-8"),
        "assets/dashboard-theme.css": (PROJECT_ROOT / "app" / "static" / "dashboard-theme.css").read_text(
            encoding="utf-8"
        ),
        "assets/dashboard.js": dashboard_bundle,
    }
    return artifacts, dashboard_bundle


def generate_static_demo(output_dir: Path | None = None, *, check: bool = False) -> Path | int:
    if output_dir is None:
        output_dir = Path(__file__).resolve().parent.parent / "docs"
    artifacts, dashboard_bundle = render_static_demo()

    if check:
        stale: list[str] = []
        for rel_path, expected in artifacts.items():
            target = output_dir / rel_path
            if not target.is_file() or target.read_text(encoding="utf-8") != expected:
                stale.append(
                    str(target.relative_to(PROJECT_ROOT)) if target.is_relative_to(PROJECT_ROOT) else str(target)
                )
        if stale:
            print(
                "Static GitHub Pages demo is out of date: "
                + ", ".join(stale)
                + "\nRun: .venv/bin/python scripts/generate_static_demo.py"
            )
            return 1
        print("Static GitHub Pages demo is up to date.")
        return 0

    output_dir.mkdir(parents=True, exist_ok=True)
    DASHBOARD_BUNDLE_PATH.write_text(dashboard_bundle, encoding="utf-8")

    output_file = output_dir / "index.html"
    for rel_path, content in artifacts.items():
        target = output_dir / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    # Write .nojekyll so GitHub Pages does not run Jekyll processing
    (output_dir / ".nojekyll").write_text("", encoding="utf-8")

    # Ensure root favicon.ico exists in output_dir
    assets_favicon = output_dir / "assets" / "favicon.ico"
    if not assets_favicon.is_file():
        assets_favicon = PROJECT_ROOT / "docs" / "assets" / "favicon.ico"
    if assets_favicon.is_file():
        import shutil

        shutil.copyfile(assets_favicon, output_dir / "favicon.ico")

    # Create static icon fallbacks for root deployment requests
    static_icons_dir = output_dir / "static" / "icons"
    static_icons_dir.mkdir(parents=True, exist_ok=True)
    (static_icons_dir / "icon-192.svg").write_text(OMNISCROBBLE_ICON_SVG, encoding="utf-8")
    (static_icons_dir / "icon-512.svg").write_text(OMNISCROBBLE_ICON_SVG, encoding="utf-8")

    print(f"Generated standalone GitHub Pages demo at: {output_file} ({output_file.stat().st_size:,} bytes)")
    return output_file


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Generate or verify the standalone GitHub Pages demo.")
    parser.add_argument("--check", action="store_true", help="Verify docs/ demo files are up to date without writing.")
    args = parser.parse_args()
    result = generate_static_demo(check=args.check)
    if args.check:
        raise SystemExit(int(result) if isinstance(result, int) else 0)
