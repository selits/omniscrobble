"""Webhook endpoint card and active playback stream banner renderers."""

from __future__ import annotations

from app.services.dashboard_cards.html_utils import esc, render_card_template, safe_http_url
from app.services.dashboard_cards.models import ActivePlaybackCardView, PlaybackSessionView, WebhookSectionView


def render_webhook_section(view: WebhookSectionView) -> str:
    """Render media server webhook URL card with tab switching or masked lock badge."""
    if not view.full_webhook_url:
        return (
            '<div class="u-margin-top-18px"><div class="info-label">Media Server Webhook Endpoints</div>'
            '<div class="webhook-help">Configure External Server URL in Settings Hub → General to generate '
            "webhook URLs. The application will not guess a public address from the request host.</div></div>"
        )
    if view.is_admin:
        return render_card_template(
            "webhook_admin.html",
            {
                "{{PLEX_URL}}": esc(view.full_webhook_url),
                "{{JELLYFIN_URL}}": esc(view.full_jellyfin_url),
                "{{EMBY_URL}}": esc(view.full_emby_url),
            },
        )
    return render_card_template(
        "webhook_masked.html",
        {"{{MASKED_URL}}": esc(view.masked_webhook_url)},
    )


def _format_duration_minutes(ms: int) -> str:
    mins = max(0, int(round(ms / 60000.0)))
    return f"{mins}m"


def _manual_badge_text(session: PlaybackSessionView, *, is_finished: bool) -> str:
    status = session.manual_status
    if is_finished:
        return {
            "delivered": "Manual Playback — Delivered",
            "partial": "Manual Playback — Partial Delivery",
            "completed_pending_delivery": "Manual Playback — Delivery Queued",
            "uncertain": "Manual Playback — Uncertain Delivery",
            "failed": "Manual Playback — Delivery Failed",
            "skipped": "Manual Playback — Skipped",
            "cancelled": "Manual Playback — Cancelled",
            "superseded_by_native": "Manual Playback — Superseded by Player",
        }.get(status, "Manual Playback — Ended")
    return {
        "paused": "Manual Playback — Paused",
        "completion_due": "Manual Playback — Completion Due",
        "confirmation_required": "Manual Playback — Confirmation Required",
        "legacy_stuck": "Manual Playback — Legacy Session",
        "superseded_by_native": "Manual Playback — Superseded by Player",
        "completing": "Manual Playback — Completing",
        "uncertain": "Manual Playback — Completion Interrupted",
    }.get(status, "Manual Playback — Start-Only" if session.manual_mode == "start_only" else "Manual Playback — Timed")


def _render_extra_sessions(sessions: tuple[PlaybackSessionView, ...], *, is_admin: bool) -> str:
    rows: list[str] = []
    for s in sessions:
        if s.is_manual:
            badge = _manual_badge_text(s, is_finished=False)
        else:
            badge = {
                "playing": "Currently Streaming",
                "buffering": "Buffering",
                "ending": "Waiting for Plex",
            }.get(s.state, "Paused")
        user_dev = (
            f"• {s.username}"
            + (f" on {s.player}" if (is_admin and s.player) else "")
            + (f" ({s.device})" if (is_admin and s.device) else "")
        )
        if s.is_manual:
            if s.manual_mode == "timed" and s.runtime_ms > 0:
                prog_text = f"Estimated {s.progress:.1f}%" + (f" • {s.remaining_str}" if s.remaining_str else "")
            else:
                prog_text = s.remaining_str or "Progress unavailable"
        elif s.progress_available:
            prog_text = f"{s.progress:.1f}%" + (f" • {s.remaining_str}" if s.remaining_str else "")
        else:
            prog_text = "Progress unavailable"

        actions: list[str] = []
        if is_admin and s.is_manual and s.key:
            is_timed = s.manual_mode == "timed"
            m_status = s.manual_status
            completing = m_status == "completing"
            uncertain = m_status == "uncertain"
            data_attrs = (
                f' data-session-key="{esc(s.key)}" data-generation="{esc(s.generation)}"'
                f' data-manual-status="{esc(m_status)}"'
            )
            title_attr = esc(s.title)
            if not completing and not uncertain:
                if is_timed and s.state == "playing" and m_status != "superseded_by_native":
                    actions.append(
                        f'<button type="button" class="btn-sm playback-manual-btn"'
                        f' data-manual-action="pause"{data_attrs}'
                        f' aria-label="Pause {title_attr}">Pause</button>'
                    )
                if is_timed and m_status in {"paused", "confirmation_required"}:
                    actions.append(
                        f'<button type="button" class="btn-sm playback-manual-btn"'
                        f' data-manual-action="resume"{data_attrs}'
                        f' aria-label="Resume {title_attr}">Resume</button>'
                    )
            if not completing:
                actions.append(
                    f'<button type="button" class="btn-sm playback-manual-btn playback-manual-btn-primary"'
                    f' data-manual-action="finish"{data_attrs}'
                    f' aria-label="Finish Now {title_attr}">Finish Now</button>'
                )
                cancel_label = "Dismiss" if uncertain else "Cancel"
                actions.append(
                    f'<button type="button" class="btn-sm playback-manual-btn playback-manual-btn-danger"'
                    f' data-manual-action="cancel"{data_attrs}'
                    f' aria-label="{cancel_label} {title_attr}">{cancel_label}</button>'
                )
        trakt_href = safe_http_url(s.trakt_url, default="https://trakt.tv")
        actions.append(
            f'<a href="{trakt_href}" target="_blank" rel="noopener noreferrer"'
            f' class="btn-sm playback-link">View on Trakt ↗</a>'
        )
        rows.append(
            '<div class="playback-extra-session" role="listitem">'
            '<div class="playback-extra-session-info">'
            '<div class="playback-extra-session-meta">'
            f'<span class="playback-extra-session-badge">{esc(badge)}</span>'
            f'<span class="playback-user-device">{esc(user_dev)}</span>'
            "</div>"
            f'<div class="playback-extra-session-title">{esc(s.title)}</div>'
            f'<div class="playback-extra-session-progress">{esc(prog_text)}</div>'
            "</div>"
            f'<div class="playback-actions">{"".join(actions)}</div>'
            "</div>"
        )
    return "".join(rows)


def render_active_playback_card(
    view: ActivePlaybackCardView, movie_threshold: float = 90.0, episode_threshold: float = 80.0
) -> str:
    """Render active playback stream banner card with progress bar."""
    poster_url: str | None = None
    backdrop_url: str | None = None
    if view.active_session is not None:
        s = view.active_session
        card_hidden = ""
        playback_state = "playing" if s.state == "playing" else "paused"
        if s.is_manual:
            badge_text = _manual_badge_text(s, is_finished=False)
        else:
            badge_text = {
                "playing": "Currently Streaming",
                "buffering": "Buffering",
                "ending": "Waiting for Plex",
            }.get(s.state, "Paused")
        user_dev = (
            f"• {s.username}"
            + (f" on {s.player}" if (view.is_admin and s.player) else "")
            + (f" ({s.device})" if (view.is_admin and s.device) else "")
        )
        stream_title = s.title
        stream_url = s.trakt_url
        poster_url = s.poster_url
        backdrop_url = s.backdrop_url or poster_url
    elif view.recently_finished is not None:
        f = view.recently_finished
        card_hidden = ""
        playback_state = "finished"
        badge_text = _manual_badge_text(f, is_finished=True) if f.is_manual else "Playback Ended"
        user_dev = f"• {f.username}" + (f" on {f.player}" if (view.is_admin and f.player) else "")
        stream_title = f.title
        stream_url = f.trakt_url
        poster_url = f.poster_url
        backdrop_url = f.backdrop_url or poster_url
    else:
        card_hidden = "hidden"
        playback_state = "playing"
        badge_text = "Currently Streaming"
        user_dev = ""
        stream_title = ""
        stream_url = "https://trakt.tv"

    session = view.active_session or view.recently_finished
    progress_label = "Playback Progress"
    stream_prog_text = "Progress unavailable"
    stream_prog_width = "0%"
    progress_track_hidden = "hidden"
    if session is not None and session.is_manual:
        if session.manual_mode == "timed" and session.runtime_ms > 0:
            progress_label = "Manual playback — estimated progress"
            stream_prog_text = f"Estimated {session.progress:.1f}%"
            if view.active_session is not None and session.remaining_str:
                stream_prog_text += f" • {session.remaining_str}"
            stream_prog_width = f"{session.progress}%"
            progress_track_hidden = ""
        else:
            progress_label = "Manual playback — no timer"
            stream_prog_text = session.remaining_str or "Progress unavailable"
            progress_track_hidden = "hidden"
    elif session is not None and session.progress_available:
        stream_prog_text = f"{session.progress:.1f}%"
        if session.progress_estimated:
            label = "Stale estimate" if session.progress_stale else "Estimated"
            stream_prog_text = f"{label} {stream_prog_text}"
        elif session.progress_stale:
            stream_prog_text = f"Last measured {stream_prog_text}"
        if view.active_session is not None and session.remaining_str:
            stream_prog_text += f" • {session.remaining_str}"
        stream_prog_width = f"{session.progress}%"
        progress_track_hidden = ""

    if backdrop_url:
        backdrop_style = f"background-image: url('{esc(backdrop_url)}');"
    else:
        backdrop_style = (
            "background: radial-gradient(circle at top right, "
            "var(--accent-glow, rgba(56, 189, 248, 0.3)), transparent 60%);"
        )

    threshold_status = ""
    active = view.active_session
    if active is not None and active.is_manual:
        parts: list[str] = []
        if active.manual_mode == "timed" and active.runtime_ms > 0:
            eff_thresh = active.threshold_percent or (
                movie_threshold if active.media_type == "movie" else episode_threshold
            )
            parts.append(f"Runtime: {_format_duration_minutes(active.runtime_ms)}")
            parts.append(f"Elapsed: {_format_duration_minutes(active.elapsed_ms)}")
            parts.append(f"Threshold: {eff_thresh:g}%")
        elif active.manual_status == "legacy_stuck":
            parts.append("Legacy manual session — no auto-completion scheduled")
        else:
            parts.append("Start-only mode — use Finish Now or Mark Watched to record history")
        if view.is_admin:
            if active.selected_trackers is not None:
                parts.append(f"Targets: {', '.join(active.selected_trackers) if active.selected_trackers else 'none'}")
            else:
                parts.append("Targets: all enabled")
            parts.append("Co-Watch" if active.cowatch_intended else "Solo")
        threshold_status = " · ".join(parts)
    elif active is not None and active.progress_available:
        threshold = movie_threshold if active.media_type == "movie" else episode_threshold
        remaining = round(max(0.0, threshold - active.progress), 1)
        measurement_below_threshold = active.observed_offset_ms * 100 < threshold * active.duration_ms
        threshold_status = f"Threshold: {threshold:g}%"
        if active.progress_stale:
            threshold_status += " · awaiting a fresh measurement"
        elif active.progress_estimated and remaining == 0 and measurement_below_threshold:
            threshold_status += " · reached by estimate"
        else:
            threshold_status += f" · {remaining:g} percentage points remaining"
            if active.state == "playing" and active.duration_ms > 0 and remaining > 0:
                seconds = round(active.duration_ms / 1000 * remaining / 100)
                threshold_status += f" · about {seconds // 60}m to threshold"
    delivery_status = ""
    delivery_status_hidden = "hidden"
    if active is not None:
        if active.is_manual:
            if active.manual_status == "confirmation_required":
                delivery_status = "Confirmation required before finishing or resuming"
                delivery_status_hidden = ""
            elif active.manual_status == "legacy_stuck":
                delivery_status = "Legacy session detected · confirm Finish Now or Cancel"
                delivery_status_hidden = ""
            elif active.manual_status == "uncertain":
                delivery_status = "Previous completion was interrupted · check history before Finish Now or Dismiss"
                delivery_status_hidden = ""
            elif active.manual_status == "superseded_by_native":
                delivery_status = "Held because native playback started for this item"
                delivery_status_hidden = ""
            elif active.manual_status == "completion_due":
                delivery_status = "Completion threshold reached · awaiting worker delivery"
                delivery_status_hidden = ""
        elif active.state == "ending":
            delivery_status = "Completion deferred · waiting for Plex verification"
            delivery_status_hidden = ""
        elif not active.progress_available and active.progress_state == "unknown":
            delivery_status = "Playback detected · awaiting Plex progress measurement"
            delivery_status_hidden = ""
    elif view.recently_finished is not None and view.recently_finished.is_manual:
        rf = view.recently_finished
        if rf.remaining_str:
            delivery_status = rf.remaining_str
            delivery_status_hidden = ""

    extra_html = _render_extra_sessions(view.extra_sessions, is_admin=view.is_admin) if active is not None else ""
    extra_hidden = "" if extra_html else "hidden"

    return render_card_template(
        "active_playback.html",
        {
            "{{PLAYBACK_STATE}}": playback_state,
            "{{CARD_HIDDEN}}": card_hidden,
            "{{BACKDROP_STYLE}}": backdrop_style,
            "{{POSTER_SRC}}": esc(poster_url) if poster_url else "",
            "{{POSTER_IMG_HIDDEN}}": "hidden" if not poster_url else "",
            "{{POSTER_FALLBACK_HIDDEN}}": "hidden" if poster_url else "",
            "{{BADGE_TEXT}}": badge_text,
            "{{USER_DEV}}": esc(user_dev),
            "{{STREAM_TITLE}}": esc(stream_title),
            "{{STREAM_URL}}": safe_http_url(stream_url, default="https://trakt.tv"),
            "{{PROGRESS_LABEL}}": esc(progress_label),
            "{{STREAM_PROG_TEXT}}": esc(stream_prog_text),
            "{{STREAM_PROG_WIDTH}}": stream_prog_width,
            "{{PROGRESS_TRACK_HIDDEN}}": progress_track_hidden,
            "{{MOVIE_THRESHOLD}}": str(movie_threshold),
            "{{EPISODE_THRESHOLD}}": str(episode_threshold),
            "{{THRESHOLD_STATUS}}": esc(threshold_status),
            "{{DELIVERY_STATUS}}": esc(delivery_status),
            "{{DELIVERY_STATUS_HIDDEN}}": delivery_status_hidden,
            "{{EXTRA_SESSIONS_HIDDEN}}": extra_hidden,
            "{{EXTRA_SESSIONS_HTML}}": extra_html,
        },
    )
