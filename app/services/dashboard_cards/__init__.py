"""Feature-oriented dashboard card renderers and typed view models."""

from __future__ import annotations

from app.services.dashboard_cards.activity import (
    format_action_label,
    render_activity_table_rows,
    render_status_badge,
    render_tracker_delivery_badges,
    should_display_cowatch_badge,
)
from app.services.dashboard_cards.analytics import render_analytics_card
from app.services.dashboard_cards.household import render_cowatch_card
from app.services.dashboard_cards.html_utils import esc, render_template_tokens, safe_http_url, url_quote
from app.services.dashboard_cards.integrations import (
    TRACKER_HUB_CATALOG,
    build_multi_tracker_hub_view,
    render_arr_bridge_card,
    render_ecosystem_card,
    render_multi_tracker_hub_card,
)
from app.services.dashboard_cards.models import (
    ActivePlaybackCardView,
    AnalyticsCardView,
    ArrBridgeCardView,
    CowatchAccountView,
    CowatchCardView,
    EcosystemCardView,
    EcosystemServiceView,
    HouseholdRuleView,
    MultiTrackerHubView,
    PlaybackSessionView,
    ReconciliationCardView,
    TrackerHubItemView,
    WebhookSectionView,
)
from app.services.dashboard_cards.playback_webhooks import render_active_playback_card, render_webhook_section
from app.services.dashboard_cards.reconciliation_backup import render_backup_card, render_reconciliation_card

__all__ = [
    "ActivePlaybackCardView",
    "AnalyticsCardView",
    "ArrBridgeCardView",
    "CowatchAccountView",
    "CowatchCardView",
    "EcosystemCardView",
    "EcosystemServiceView",
    "HouseholdRuleView",
    "MultiTrackerHubView",
    "PlaybackSessionView",
    "ReconciliationCardView",
    "TRACKER_HUB_CATALOG",
    "TrackerHubItemView",
    "WebhookSectionView",
    "build_multi_tracker_hub_view",
    "esc",
    "format_action_label",
    "render_active_playback_card",
    "render_activity_table_rows",
    "render_analytics_card",
    "render_arr_bridge_card",
    "render_backup_card",
    "render_cowatch_card",
    "render_ecosystem_card",
    "render_multi_tracker_hub_card",
    "render_reconciliation_card",
    "render_status_badge",
    "render_template_tokens",
    "render_tracker_delivery_badges",
    "render_webhook_section",
    "safe_http_url",
    "should_display_cowatch_badge",
    "url_quote",
]
