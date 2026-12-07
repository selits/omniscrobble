"""Personal Analytics & Viewing Habits card renderer."""

from __future__ import annotations

from app.services.dashboard_cards.html_utils import esc, load_card_template, render_card_template
from app.services.dashboard_cards.models import AnalyticsCardView


def render_analytics_card(view: AnalyticsCardView) -> str:
    """Render the Personal Analytics, Viewing Habits & OmniWrapped card."""
    cw_pct = view.cowatch_ratio_percent
    solo_pct = 100 - cw_pct if (view.solo_hours + view.cowatch_hours > 0) else 100

    server_badges = "".join(
        '<span class="u-background-bg-surface u-border-1px-solid-334155 u-color-text-heading '
        'u-padding-2px-8px u-border-radius-4px u-font-size-11px u-font-weight-600 u-margin-right-6px">'
        f'{esc(srv)}: <strong class="u-color-accent-color">{pct}%</strong></span>'
        for srv, pct in view.server_distribution
    )

    if view.top_show_name:
        top_show_label = f"📺 {esc(view.top_show_name)} ({view.top_show_episodes} eps)"
    else:
        top_show_label = "📺 No series logged yet"

    genre_tags = "".join(
        '<span class="u-background-bg-page u-border-1px-solid-334155 u-color-text-muted '
        f'u-padding-2px-7px u-border-radius-4px u-font-size-10px u-margin-right-4px">{esc(genre)}</span>'
        for genre in view.top_genres[:4]
    )

    admin_debugger_btn = ""
    analytics_export_html = ""
    if view.is_admin:
        admin_debugger_btn = (
            '<button onclick="openWebhookDebuggerModal()" '
            'class="btn-sm u-background-bg-surface u-border-1px-solid-475569 '
            "u-color-text-heading u-padding-5px-10px u-font-size-11px u-font-weight-600 "
            'u-cursor-pointer u-display-inline-flex u-align-items-center u-gap-5px">'
            "<span>🔍</span><span>Webhook Inspector</span></button>"
        )
        analytics_export_html = load_card_template("analytics_export.html")

    if view.unique_titles > 0 and view.unique_titles != view.total_scrobbles:
        scrobbles_sub = f"{view.movies_watched} movies &bull; {view.episodes_watched} eps ({view.unique_titles} unique)"
    else:
        scrobbles_sub = f"{view.movies_watched} movies &bull; {view.episodes_watched} eps"

    return render_card_template(
        "analytics.html",
        {
            "{{ADMIN_DEBUGGER_BTN}}": admin_debugger_btn,
            "{{ANALYTICS_EXPORT_HTML}}": analytics_export_html,
            "{{WATCH_TIME}}": esc(view.watch_time),
            "{{TOTAL_SCROBBLES}}": str(view.total_scrobbles),
            "{{SCROBBLES_SUB}}": scrobbles_sub,
            "{{CW_PCT}}": str(cw_pct),
            "{{COWATCH_HOURS}}": str(view.cowatch_hours),
            "{{SOLO_HOURS}}": str(view.solo_hours),
            "{{RATINGS}}": str(view.ratings_submitted),
            "{{SOLO_PCT}}": str(solo_pct),
            "{{SERVER_BADGES}}": server_badges,
            "{{TOP_SHOW_LABEL}}": top_show_label,
            "{{GENRE_TAGS}}": genre_tags,
        },
    )
