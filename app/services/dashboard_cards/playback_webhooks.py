"""Webhook endpoint card and active playback stream banner renderers."""

from __future__ import annotations

from app.services.dashboard_cards.html_utils import esc, render_card_template, safe_http_url
from app.services.dashboard_cards.models import ActivePlaybackCardView, WebhookSectionView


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
        stream_prog_text = f"{s.progress:.1f}%"
        if s.remaining_str:
            stream_prog_text += f" • {s.remaining_str}"
        stream_prog_width = f"{s.progress}%"
        poster_url = s.poster_url
        backdrop_url = s.backdrop_url or poster_url
    elif view.recently_finished is not None:
        f = view.recently_finished
        card_hidden = ""
        playback_state = "finished"
        badge_text = "Recently Finished"
        user_dev = f"• {f.username}" + (f" on {f.player}" if (view.is_admin and f.player) else "")
        stream_title = f.title
        stream_url = f.trakt_url
        stream_prog_text = "100.0% • Finished"
        stream_prog_width = "100%"
        poster_url = f.poster_url
        backdrop_url = f.backdrop_url or poster_url
    else:
        card_hidden = "hidden"
        playback_state = "playing"
        badge_text = "Currently Streaming"
        user_dev = ""
        stream_title = ""
        stream_url = "https://trakt.tv"
        stream_prog_text = "0.0%"
        stream_prog_width = "0%"

    if backdrop_url:
        backdrop_style = f"background-image: url('{esc(backdrop_url)}');"
    else:
        backdrop_style = (
            "background: radial-gradient(circle at top right, "
            "var(--accent-glow, rgba(56, 189, 248, 0.3)), transparent 60%);"
        )

    threshold_status = ""
    if view.active_session is not None:
        threshold = movie_threshold if view.active_session.media_type == "movie" else episode_threshold
        remaining = max(0.0, threshold - view.active_session.progress)
        until_eligible = ""
        if view.active_session.duration_ms > 0 and remaining > 0:
            seconds = round(view.active_session.duration_ms / 1000 * remaining / 100)
            until_eligible = f" · about {seconds // 60}m until eligible"
        threshold_status = f"Threshold: {threshold:g}% · {remaining:g}% remaining{until_eligible}"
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
            "{{STREAM_PROG_TEXT}}": esc(stream_prog_text),
            "{{STREAM_PROG_WIDTH}}": stream_prog_width,
            "{{THRESHOLD_STATUS}}": esc(threshold_status),
        },
    )
