"""Server-Side Dashboard HTML Rendering Facade for Omniscrobble.

Delegates card rendering and typed presentation models to ``app.services.dashboard_cards``
while preserving the public ``DashboardRenderer`` facade and module-level helpers.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from functools import lru_cache
from typing import TYPE_CHECKING, Any, cast

from app.config import Config
from app.services.dashboard_cards import (
    ActivePlaybackCardView,
    AnalyticsCardView,
    ArrBridgeCardView,
    CowatchAccountView,
    CowatchCardView,
    EcosystemCardView,
    HouseholdRuleView,
    ReconciliationCardView,
    WebhookSectionView,
    build_multi_tracker_hub_view,
    format_action_label,
    render_active_playback_card,
    render_activity_table_rows,
    render_analytics_card,
    render_arr_bridge_card,
    render_backup_card,
    render_cowatch_card,
    render_ecosystem_card,
    render_multi_tracker_hub_card,
    render_reconciliation_card,
    render_status_badge,
    render_template_tokens,
    render_tracker_delivery_badges,
    render_webhook_section,
    should_display_cowatch_badge,
)

if TYPE_CHECKING:
    from app.services.settings_manager import SettingsManager

__all__ = [
    "DashboardRenderer",
    "format_action_label",
    "render_status_badge",
    "render_tracker_delivery_badges",
    "should_display_cowatch_badge",
]


class DashboardRenderer:
    """Renders server-side HTML components and cards for the Omniscrobble dashboard."""

    def __init__(self, config: type[Config] = Config, *, settings: SettingsManager | None = None) -> None:
        self.config = config
        self._settings = settings

    @property
    def settings(self) -> SettingsManager:
        if self._settings is not None:
            return self._settings
        from app.services.settings_manager import settings_mgr

        return cast("SettingsManager", settings_mgr)

    @staticmethod
    def render_activity_table_rows(
        events_list: Sequence[Mapping[str, Any]],
        is_admin: bool,
        is_demo: bool,
        cowatch_user: str,
        is_cowatch_show_fn: Callable[[str | None], bool],
        mask_username_fn: Callable[[str | None], str],
    ) -> tuple[str, str, str, str]:
        """Render recent activity table rows and pagination metadata."""
        return render_activity_table_rows(
            events_list,
            is_admin=is_admin,
            is_demo=is_demo,
            cowatch_user=cowatch_user,
            is_cowatch_show_fn=is_cowatch_show_fn,
            mask_username_fn=mask_username_fn,
        )

    @staticmethod
    def render_webhook_section(
        full_webhook_url: str,
        full_jellyfin_url: str,
        full_emby_url: str,
        masked_webhook_url: str,
        is_admin: bool,
    ) -> str:
        """Render media server webhook URL card with tab switching or masked lock badge."""
        return render_webhook_section(
            WebhookSectionView(
                full_webhook_url=full_webhook_url,
                full_jellyfin_url=full_jellyfin_url,
                full_emby_url=full_emby_url,
                masked_webhook_url=masked_webhook_url,
                is_admin=is_admin,
            )
        )

    @staticmethod
    def render_active_playback_card(
        active_sessions: Sequence[Mapping[str, Any]],
        recently_finished: Mapping[str, Any] | None,
        is_admin: bool,
        movie_threshold: float = 90.0,
        episode_threshold: float = 80.0,
    ) -> str:
        """Render active playback stream banner card with progress bar."""
        view = ActivePlaybackCardView.from_raw(active_sessions, recently_finished, is_admin=is_admin)
        return render_active_playback_card(view, movie_threshold, episode_threshold)

    @staticmethod
    def render_cowatch_card(
        cw_user: str,
        cw_user_display: str,
        cw_shows: Sequence[str],
        cw_devices: Sequence[str],
        configured_users: Sequence[Mapping[str, Any]],
        cw_trackers: Mapping[str, Mapping[str, Any]],
        sonarr_configured: bool,
        cowatch_movies: bool,
        is_admin: bool,
        is_demo: bool,
        raw_username: str | None,
        mask_username_fn: Callable[[str | None], str],
        household_rules: Sequence[Mapping[str, Any]] | None = None,
    ) -> str:
        """Render Watch Together & Multi-User Accounts management card."""
        view = CowatchCardView(
            cw_user=cw_user,
            cw_user_display=cw_user_display,
            cw_shows=tuple(cw_shows),
            cw_devices=tuple(cw_devices),
            configured_users=tuple(CowatchAccountView.from_raw(u) for u in configured_users),
            cw_trackers=cw_trackers,
            sonarr_configured=sonarr_configured,
            cowatch_movies=cowatch_movies,
            is_admin=is_admin,
            is_demo=is_demo,
            raw_username=raw_username,
            household_rules=tuple(HouseholdRuleView.from_raw(r) for r in (household_rules or ())),
        )
        return render_cowatch_card(view, mask_username_fn=mask_username_fn)

    @staticmethod
    def render_reconciliation_card(
        sync_status: Mapping[str, Any],
        bg_sync_state: Mapping[str, Any],
        bg_interval_hours: int,
        is_admin: bool,
        repo_url: str,
    ) -> str:
        """Render two-way library reconciliation and automated cloud sync card."""
        view = ReconciliationCardView.from_raw(
            sync_status,
            bg_sync_state,
            bg_interval_hours=bg_interval_hours,
            is_admin=is_admin,
            repo_url=repo_url,
        )
        return render_reconciliation_card(view)

    @staticmethod
    def render_backup_card(is_admin: bool) -> str:
        """Render system operations, backup download/restore, and observability card."""
        return render_backup_card(is_admin=is_admin)

    @staticmethod
    def render_ecosystem_card(eco_data: Mapping[str, Any], is_admin: bool) -> str:
        """Render multi-server ecosystem health topology card."""
        view = EcosystemCardView.from_raw(eco_data, is_admin=is_admin)
        return render_ecosystem_card(view)

    def render_multi_tracker_hub_card(
        self,
        trk_status_all: Mapping[str, Any],
        is_admin: bool,
        is_demo: bool,
        trakt_authenticated: bool,
        mask_username_fn: Callable[[str | None], str],
    ) -> str:
        """Render unified Multi-Tracker Architecture Hub card with 9 cloud tracker cards."""
        view = build_multi_tracker_hub_view(
            trk_status_all,
            is_admin=is_admin,
            is_demo=is_demo,
            trakt_authenticated=trakt_authenticated,
            anime_auto_detect=bool(self.config.ANIME_AUTO_DETECT),
            is_tracker_enabled_fn=self.settings.is_tracker_enabled,
            mask_username_fn=mask_username_fn,
        )
        return render_multi_tracker_hub_card(view)

    def render_arr_bridge_card(self, arr_status: Mapping[str, Any], is_admin: bool, repo_url: str) -> str:
        """Render Content Bridge & *Arr Watchlist Automation card."""
        view = ArrBridgeCardView.from_raw(
            arr_status,
            notify_on_add=bool(self.config.ARR_NOTIFY_ON_ADD),
            is_admin=is_admin,
            repo_url=repo_url,
        )
        return render_arr_bridge_card(view)

    @staticmethod
    def render_analytics_card(analytics: Mapping[str, Any], is_admin: bool) -> str:
        """Render the Personal Analytics, Viewing Habits & OmniWrapped card."""
        view = AnalyticsCardView.from_raw(analytics, is_admin=is_admin)
        return render_analytics_card(view)

    @staticmethod
    def render_template(template: str, replacements: Mapping[str, str]) -> str:
        """Substitute all replacement tokens into dashboard HTML template."""
        return render_template_tokens(template, replacements)


@lru_cache(maxsize=1)
def _legacy_default() -> DashboardRenderer:
    """Construct the compatibility default only when explicitly requested."""
    Config.ensure_environment()
    return DashboardRenderer()


def __getattr__(name: str) -> Any:
    if name == "dashboard_renderer":
        return _legacy_default()
    raise AttributeError(name)
