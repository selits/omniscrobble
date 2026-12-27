"""Typed presentation view models for server-rendered dashboard cards."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any


def _as_bool(value: object, default: bool = False) -> bool:
    return default if value is None else bool(value)


def _as_int(value: object, default: int = 0) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return default
    return default


def _as_float(value: object, default: float = 0.0) -> float:
    if isinstance(value, bool):
        return float(int(value))
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return default
    return default


def _as_str(value: object, default: str = "") -> str:
    return default if value is None else str(value)


def _as_optional_str(value: object) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text if text else None


@dataclass(frozen=True)
class WebhookSectionView:
    full_webhook_url: str
    full_jellyfin_url: str
    full_emby_url: str
    masked_webhook_url: str
    is_admin: bool


@dataclass(frozen=True)
class PlaybackSessionView:
    state: str
    username: str
    title: str
    trakt_url: str
    progress: float
    media_type: str = "movie"
    duration_ms: int = 0
    observed_offset_ms: int = 0
    progress_available: bool = True
    progress_estimated: bool = False
    progress_stale: bool = False
    progress_state: str = ""
    player: str = ""
    device: str = ""
    remaining_str: str = ""
    poster_url: str | None = None
    backdrop_url: str | None = None
    key: str = ""
    generation: str = ""
    is_manual: bool = False
    manual_mode: str = ""
    manual_status: str = ""
    manual_reason_code: str = ""
    runtime_ms: int = 0
    runtime_source: str = ""
    elapsed_ms: int = 0
    remaining_ms: int = 0
    due_at_utc: float | None = None
    threshold_percent: float = 0.0
    selected_trackers: tuple[str, ...] | None = None
    cowatch_intended: bool = False
    cowatch_partner: str = ""
    destination_outcomes: Mapping[str, Any] | None = None

    @classmethod
    def from_raw(cls, raw: Mapping[str, Any], *, default_state: str = "playing") -> PlaybackSessionView:
        poster_url = _as_optional_str(raw.get("poster_url"))
        backdrop_url = _as_optional_str(raw.get("backdrop_url")) or poster_url
        raw_trackers = raw.get("selected_trackers")
        selected_trackers = (
            tuple(str(t) for t in raw_trackers if str(t).strip()) if isinstance(raw_trackers, list) else None
        )
        raw_due = raw.get("due_at_utc")
        due_at = float(raw_due) if isinstance(raw_due, (int, float)) and not isinstance(raw_due, bool) else None
        raw_outcomes = raw.get("destination_outcomes")
        return cls(
            state=_as_str(raw.get("state"), default_state),
            username=_as_str(raw.get("username")),
            title=_as_str(raw.get("title")),
            trakt_url=_as_str(raw.get("trakt_url"), "https://trakt.tv"),
            progress=_as_float(raw.get("progress"), 0.0),
            media_type=_as_str(raw.get("media_type"), "movie"),
            duration_ms=_as_int(raw.get("duration_ms"), 0),
            observed_offset_ms=_as_int(raw.get("observed_offset_ms"), 0),
            progress_available=raw.get("progress_available") is not False,
            progress_estimated=raw.get("progress_estimated") is True,
            progress_stale=raw.get("progress_stale") is True,
            progress_state=_as_str(raw.get("progress_state")),
            player=_as_str(raw.get("player")),
            device=_as_str(raw.get("device")),
            remaining_str=_as_str(raw.get("remaining_str")),
            poster_url=poster_url,
            backdrop_url=backdrop_url,
            key=_as_str(raw.get("key")),
            generation=_as_str(raw.get("generation")),
            is_manual=raw.get("is_manual") is True,
            manual_mode=_as_str(raw.get("manual_mode")),
            manual_status=_as_str(raw.get("manual_status")),
            manual_reason_code=_as_str(raw.get("manual_reason_code")),
            runtime_ms=_as_int(raw.get("runtime_ms"), 0),
            runtime_source=_as_str(raw.get("runtime_source")),
            elapsed_ms=_as_int(raw.get("elapsed_ms"), 0),
            remaining_ms=_as_int(raw.get("remaining_ms"), 0),
            due_at_utc=due_at,
            threshold_percent=_as_float(raw.get("threshold_percent"), 0.0),
            selected_trackers=selected_trackers,
            cowatch_intended=raw.get("cowatch_intended") is True,
            cowatch_partner=_as_str(raw.get("cowatch_partner")),
            destination_outcomes=raw_outcomes if isinstance(raw_outcomes, Mapping) else None,
        )


@dataclass(frozen=True)
class ActivePlaybackCardView:
    active_session: PlaybackSessionView | None
    recently_finished: PlaybackSessionView | None
    is_admin: bool
    extra_sessions: tuple[PlaybackSessionView, ...] = ()

    @classmethod
    def from_raw(
        cls,
        active_sessions: Sequence[Mapping[str, Any]],
        recently_finished: Mapping[str, Any] | None,
        *,
        is_admin: bool,
    ) -> ActivePlaybackCardView:
        active = PlaybackSessionView.from_raw(active_sessions[0]) if active_sessions else None
        extras = tuple(PlaybackSessionView.from_raw(s) for s in active_sessions[1:]) if len(active_sessions) > 1 else ()
        finished = (
            PlaybackSessionView.from_raw(recently_finished, default_state="finished") if recently_finished else None
        )
        return cls(active_session=active, recently_finished=finished, is_admin=is_admin, extra_sessions=extras)


@dataclass(frozen=True)
class CowatchAccountView:
    username: str
    is_default: bool = False
    is_cowatch_target: bool = False
    authenticated: bool = False
    auth_state: str = ""
    needs_reauth: bool = False

    @classmethod
    def from_raw(cls, raw: Mapping[str, Any]) -> CowatchAccountView:
        return cls(
            username=_as_str(raw.get("username")),
            is_default=_as_bool(raw.get("is_default")),
            is_cowatch_target=_as_bool(raw.get("is_cowatch_target")),
            authenticated=_as_bool(raw.get("authenticated")),
            auth_state=_as_str(raw.get("auth_state")),
            needs_reauth=_as_bool(raw.get("needs_reauth")),
        )


@dataclass(frozen=True)
class HouseholdRuleView:
    id: str
    name: str
    enabled: bool
    targets: tuple[str, ...]
    devices: tuple[str, ...]
    shows: tuple[str, ...]
    media_types: tuple[str, ...]

    @classmethod
    def from_raw(cls, raw: Mapping[str, Any]) -> HouseholdRuleView:
        return cls(
            id=_as_str(raw.get("id")),
            name=_as_str(raw.get("name"), "Rule"),
            enabled=_as_bool(raw.get("enabled"), True),
            targets=tuple(_as_str(v) for v in (raw.get("targets") or ())),
            devices=tuple(_as_str(v) for v in (raw.get("devices") or ())),
            shows=tuple(_as_str(v) for v in (raw.get("shows") or ())),
            media_types=tuple(_as_str(v) for v in (raw.get("media_types") or ())),
        )


@dataclass(frozen=True)
class CowatchCardView:
    cw_user: str
    cw_user_display: str
    cw_shows: tuple[str, ...]
    cw_devices: tuple[str, ...]
    configured_users: tuple[CowatchAccountView, ...]
    cw_trackers: Mapping[str, Mapping[str, Any]]
    sonarr_configured: bool
    cowatch_movies: bool
    is_admin: bool
    is_demo: bool
    raw_username: str | None
    household_rules: tuple[HouseholdRuleView, ...]


@dataclass(frozen=True)
class ReconciliationCardView:
    active_server: str
    plex_configured: bool
    plex_connected: bool
    jellyfin_configured: bool
    jellyfin_connected: bool
    emby_configured: bool
    emby_connected: bool
    diff_count: int
    interval_minutes: int
    sync_ratings: bool
    sync_on_startup: bool
    bg_last_run: str | None
    bg_next_run: str | None
    bg_status_text: str
    bg_interval_hours: int
    is_admin: bool
    repo_url: str

    @classmethod
    def from_raw(
        cls,
        sync_status: Mapping[str, Any],
        bg_sync_state: Mapping[str, Any],
        *,
        bg_interval_hours: int,
        is_admin: bool,
        repo_url: str,
    ) -> ReconciliationCardView:
        return cls(
            active_server=_as_str(sync_status.get("active_server"), "plex"),
            plex_configured=_as_bool(sync_status.get("plex_configured")),
            plex_connected=_as_bool(sync_status.get("plex_connected")),
            jellyfin_configured=_as_bool(sync_status.get("jellyfin_configured")),
            jellyfin_connected=_as_bool(sync_status.get("jellyfin_connected")),
            emby_configured=_as_bool(sync_status.get("emby_configured")),
            emby_connected=_as_bool(sync_status.get("emby_connected")),
            diff_count=_as_int(sync_status.get("diff_count")),
            interval_minutes=_as_int(sync_status.get("interval_minutes")),
            sync_ratings=_as_bool(sync_status.get("sync_ratings")),
            sync_on_startup=_as_bool(sync_status.get("sync_on_startup")),
            bg_last_run=_as_optional_str(bg_sync_state.get("last_run_timestamp")),
            bg_next_run=_as_optional_str(bg_sync_state.get("next_scheduled_run")),
            bg_status_text=_as_str(bg_sync_state.get("last_run_status"), "never_run"),
            bg_interval_hours=bg_interval_hours,
            is_admin=is_admin,
            repo_url=repo_url,
        )


@dataclass(frozen=True)
class EcosystemServiceView:
    id: str
    name: str
    category: str
    status: str
    badge: str
    details: str
    enabled: bool

    @classmethod
    def from_raw(cls, raw: Mapping[str, Any]) -> EcosystemServiceView:
        status = _as_str(raw.get("status"), "unknown")
        return cls(
            id=_as_str(raw.get("id")),
            name=_as_str(raw.get("name")),
            category=_as_str(raw.get("category")),
            status=status,
            badge=_as_str(raw.get("badge"), status.capitalize()),
            details=_as_str(raw.get("details")),
            enabled=_as_bool(raw.get("enabled"), True),
        )


@dataclass(frozen=True)
class EcosystemCardView:
    servers: tuple[EcosystemServiceView, ...]
    healthy_count: int
    total_count: int
    is_admin: bool

    @classmethod
    def from_raw(cls, eco_data: Mapping[str, Any], *, is_admin: bool) -> EcosystemCardView:
        raw_servers = eco_data.get("servers") or ()
        servers = tuple(EcosystemServiceView.from_raw(s) for s in raw_servers)
        return cls(
            servers=servers,
            healthy_count=_as_int(eco_data.get("healthy_count")),
            total_count=_as_int(eco_data.get("total_count"), len(servers)),
            is_admin=is_admin,
        )


@dataclass(frozen=True)
class TrackerHubItemView:
    id: str
    category: str
    icon: str
    name: str
    description_html: str
    authenticated: bool
    configured: bool
    enabled: bool
    display_user: str | None


@dataclass(frozen=True)
class MultiTrackerHubView:
    items: tuple[TrackerHubItemView, ...]
    simkl_authenticated: bool
    trakt_authenticated: bool
    anime_auto_detect: bool
    is_admin: bool
    is_demo: bool


@dataclass(frozen=True)
class ArrBridgeCardView:
    configured: bool
    sonarr_configured: bool
    sonarr_connected: bool
    radarr_configured: bool
    radarr_connected: bool
    overseerr_configured: bool
    overseerr_connected: bool
    overseerr_app_name: str
    search_on_add: bool
    notify_on_add: bool
    interval_minutes: int
    is_admin: bool
    repo_url: str
    status_checked: bool = True

    @classmethod
    def from_raw(
        cls,
        arr_status: Mapping[str, Any],
        *,
        notify_on_add: bool,
        is_admin: bool,
        repo_url: str,
    ) -> ArrBridgeCardView:
        return cls(
            configured=_as_bool(arr_status.get("configured")),
            sonarr_configured=_as_bool(arr_status.get("sonarr_configured")),
            sonarr_connected=_as_bool(arr_status.get("sonarr_connected")),
            radarr_configured=_as_bool(arr_status.get("radarr_configured")),
            radarr_connected=_as_bool(arr_status.get("radarr_connected")),
            overseerr_configured=_as_bool(arr_status.get("overseerr_configured")),
            overseerr_connected=_as_bool(arr_status.get("overseerr_connected")),
            overseerr_app_name=_as_str(arr_status.get("overseerr_app_name"), "Overseerr"),
            search_on_add=_as_bool(arr_status.get("search_on_add")),
            notify_on_add=notify_on_add,
            interval_minutes=_as_int(arr_status.get("interval_minutes")),
            is_admin=is_admin,
            repo_url=repo_url,
            status_checked=_as_bool(arr_status.get("status_checked"), True),
        )


@dataclass(frozen=True)
class AnalyticsCardView:
    watch_time: str
    total_scrobbles: int
    unique_titles: int
    movies_watched: int
    episodes_watched: int
    ratings_submitted: int
    solo_hours: float
    cowatch_hours: float
    cowatch_ratio_percent: int
    server_distribution: tuple[tuple[str, int], ...]
    top_show_name: str | None
    top_show_episodes: int
    top_genres: tuple[str, ...]
    is_admin: bool

    @classmethod
    def from_raw(cls, analytics: Mapping[str, Any], *, is_admin: bool) -> AnalyticsCardView:
        raw_dist = analytics.get("server_distribution")
        dist_map: Mapping[str, Any] = raw_dist if isinstance(raw_dist, Mapping) else {"Plex": 100}
        server_dist = tuple((_as_str(srv), _as_int(pct)) for srv, pct in dist_map.items())

        raw_shows = analytics.get("top_shows") or ()
        top_show_name: str | None = None
        top_show_episodes = 0
        if raw_shows:
            first_show = raw_shows[0]
            if isinstance(first_show, Mapping):
                top_show_name = _as_optional_str(first_show.get("show"))
                top_show_episodes = _as_int(first_show.get("episodes"))

        raw_genres = analytics.get("top_genres") or ()
        genres = tuple(
            _as_str(g.get("genre"))
            for g in list(raw_genres)[:4]
            if isinstance(g, Mapping) and g.get("genre") is not None
        )

        return cls(
            watch_time=_as_str(analytics.get("total_watch_formatted"), "0h 0m"),
            total_scrobbles=_as_int(analytics.get("total_scrobbles")),
            unique_titles=_as_int(analytics.get("unique_titles")),
            movies_watched=_as_int(analytics.get("movies_watched")),
            episodes_watched=_as_int(analytics.get("episodes_watched")),
            ratings_submitted=_as_int(analytics.get("ratings_submitted")),
            solo_hours=_as_float(analytics.get("solo_hours")),
            cowatch_hours=_as_float(analytics.get("cowatch_hours")),
            cowatch_ratio_percent=_as_int(analytics.get("cowatch_ratio_percent")),
            server_distribution=server_dist,
            top_show_name=top_show_name,
            top_show_episodes=top_show_episodes,
            top_genres=genres,
            is_admin=is_admin,
        )
