"""Construct the production service graph from one explicit configuration."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from app.clocks import Sleep, resolve_sleep
from app.dependencies import ApplicationServices, TrackerClients
from app.resources import construction_scope
from app.transports import TransportFactory

if TYPE_CHECKING:
    from collections.abc import Callable

    from app.clients.radarr_client import RadarrClient
    from app.clients.sonarr_client import SonarrClient
    from app.config import Config
    from app.plex_parser import ParsedMedia
    from app.services.analytics_manager import AnalyticsManager
    from app.services.anime_resolver import AnimeResolver
    from app.services.automation_rules import AutomationRulesManager
    from app.services.compatibility_manager import CompatibilityManager
    from app.services.digest_manager import DigestManager
    from app.services.eligibility import ObservationGuard, ViewingGuard
    from app.services.log_manager import LogManager
    from app.services.loop_prevention import LoopPreventionManager
    from app.services.multi_tracker import MultiTrackerManager
    from app.services.watch_list_manager import WatchListManager
    from app.services.webhook_debugger import WebhookDebugger


class Closable(Protocol):
    async def close(self) -> None: ...


@dataclass(kw_only=True)
class ProductionServices(ApplicationServices):
    anime_resolver: AnimeResolver
    multi_tracker: MultiTrackerManager
    watch_lists: WatchListManager
    automation_rules: AutomationRulesManager
    compatibility: CompatibilityManager
    digest: DigestManager
    logs: LogManager
    loop_prevention: LoopPreventionManager
    analytics: AnalyticsManager
    webhook_debugger: WebhookDebugger
    sonarr: SonarrClient
    radarr: RadarrClient
    transport_factory: TransportFactory | None = None
    sleep: Sleep

    async def aclose(self) -> None:
        """Release this graph's clients even if one resource fails to close."""
        if self.event_bus is not None:
            self.event_bus.close()
        tasks = list(self.worker_tasks.values())
        for task in tasks:
            task.cancel()
        clients: list[Closable] = [
            self.reconciliation.plex,
            self.reconciliation.jellyfin,
            self.reconciliation.emby,
            self.acquisition.sonarr,
            self.acquisition.radarr,
            self.acquisition.overseerr,
            self.sonarr,
            self.radarr,
            self.trackers.trakt,
            self.trackers.simkl,
            self.trackers.anilist,
            self.trackers.mal,
            self.trackers.tmdb,
            self.trackers.letterboxd,
            self.notifications,
        ]
        results: list[BaseException | None] = []
        try:
            results = await asyncio.gather(*tasks, return_exceptions=True)
            results.extend(
                await asyncio.gather(
                    self.users.close_all(exclude=tuple(clients)),
                    *(client.close() for client in clients),
                    return_exceptions=True,
                )
            )
        finally:
            self.worker_tasks.clear()
            try:
                self.logs.close()
            except Exception as error:
                results.append(error)
        for result in results:
            if isinstance(result, Exception):
                raise result


def build_services(
    config: type[Config],
    *,
    clock: Callable[[], float] | None = None,
    monotonic: Callable[[], float] | None = None,
    transport_factory: TransportFactory | None = None,
    sleep: Sleep | None = None,
    observation_guard: ObservationGuard | None = None,
    viewing_guard: ViewingGuard | None = None,
) -> ProductionServices:
    """Own clients, stores and workflow dependencies; never import app.main.

    Callers must supply all runtime paths through their configuration. Legacy
    service-module exports remain available during the handler migration.
    """
    from app.clients.anilist_client import AniListClient
    from app.clients.letterboxd_client import LetterboxdClient
    from app.clients.mal_client import MyAnimeListClient
    from app.clients.radarr_client import RadarrClient
    from app.clients.simkl_client import SimklClient
    from app.clients.sonarr_client import SonarrClient
    from app.clients.tmdb_client import TMDbClient
    from app.clients.trakt_client import TraktClient
    from app.services.analytics_manager import AnalyticsManager
    from app.services.anime_resolver import AnimeResolver
    from app.services.arr_bridge import ArrBridgeManager
    from app.services.automation_rules import AutomationRulesManager
    from app.services.cloud_sync_manager import CloudSyncManager
    from app.services.compatibility_manager import CompatibilityManager
    from app.services.cross_tracker_sync import CrossTrackerSyncManager
    from app.services.crypto_manager import CryptoManager
    from app.services.dashboard_auth_manager import DashboardAuthManager
    from app.services.digest_manager import DigestManager
    from app.services.eligibility import EligibilityPolicy, is_viewing_observation
    from app.services.event_bus import EventBus
    from app.services.household_manager import HouseholdManager
    from app.services.incognito_manager import IncognitoManager
    from app.services.incognito_store import IncognitoStore
    from app.services.log_manager import LogManager
    from app.services.loop_prevention import LoopPreventionManager
    from app.services.match_override_manager import MatchOverrideManager
    from app.services.multi_tracker import MultiTrackerManager
    from app.services.notification_incidents import NotificationIncidentStore
    from app.services.notifier import Notifier
    from app.services.playback_manager import PlaybackManager
    from app.services.queue_manager import QueueManager
    from app.services.reverse_sync_manager import ReverseSyncManager
    from app.services.settings_manager import SettingsManager
    from app.services.user_manager import UserClientManager
    from app.services.watch_list_manager import WatchListManager
    from app.services.webhook_debugger import WebhookDebugger

    with construction_scope() as resources:
        data = config.BASE_DIR / "data"
        event_bus = EventBus()
        crypto = CryptoManager(config.CONFIG_ENCRYPTION_KEY)
        settings = SettingsManager(config, crypto=crypto)
        auth = DashboardAuthManager(data / "dashboard_accounts.json", clock=clock)
        incognito = IncognitoManager(
            IncognitoStore(data / "incognito.db"),
            clock=clock,
            owner_resolver=auth.resolve_media_owner,
        )
        playback = PlaybackManager(
            clock=clock,
            monotonic=monotonic,
            state_path=data / "playback_sessions.json",
            visibility_guard=incognito.allows_active_playback,
            finished_visibility_guard=incognito.allows_finished_playback,
            plex_media_filter=lambda media: settings.is_media_allowed(media)[0],
            on_change=lambda reason, username: event_bus.publish(
                "playback", {"reason": reason}, audience="all", target_username=username
            ),
        )
        trakt = TraktClient(
            config, settings=settings, crypto=crypto, clock=clock, transport_factory=transport_factory, sleep=sleep
        )
        simkl = SimklClient(config, settings=settings, crypto=crypto, clock=clock, transport_factory=transport_factory)
        anilist = AniListClient(config, settings=settings, crypto=crypto, transport_factory=transport_factory)
        mal = MyAnimeListClient(config, settings=settings, crypto=crypto, transport_factory=transport_factory)
        tmdb = TMDbClient(config, transport_factory=transport_factory, sleep=sleep)
        tmdb_credentials = settings.get_tracker_credentials("tmdb", mask=False)
        tmdb.update_credentials(
            api_key=tmdb_credentials["api_key"],
            access_token=tmdb_credentials["access_token"],
            session_id=tmdb_credentials["session_id"],
        )

        def admit_observation(media: ParsedMedia, entrypoint: str) -> bool:
            if not is_viewing_observation(media.event):
                return True
            return settings.is_media_allowed(media)[0] and (
                observation_guard is None or observation_guard(media, entrypoint)
            )

        tracker_eligibility = EligibilityPolicy(
            media_filter=settings.is_media_allowed,
            tracker_enabled=lambda tracker: settings.is_tracker_enabled(tracker),
            observation_guard=admit_observation,
            viewing_guard=viewing_guard,
            incognito_guard=incognito.allows_operation,
            readonly_incognito_guard=incognito.permits_operation_readonly,
            saved_viewing_guard=incognito.allows_saved_media,
            manual_override_guard=incognito.allows_manual_history_override,
            active_playback_guard=playback.admits_active_observation,
            realtime_playback_guard=playback.plex_realtime_is_current,
            anime_progress_guard=incognito.allows_anime_progress,
            collection_enabled=settings.is_sync_collection_enabled,
            collection_disabled_reason=settings.get_collection_disabled_reason,
        )
        incident_store = NotificationIncidentStore(data / "notification_incidents.db", clock=clock)
        notifications = Notifier(
            config,
            settings=settings,
            clock=clock,
            transport_factory=transport_factory,
            viewing_guard=tracker_eligibility.live_viewing,
            incident_store=incident_store,
        )
        letterboxd = LetterboxdClient(
            config,
            diary_file=config.LETTERBOXD_DIARY_FILE,
            clock=clock,
            eligibility_policy=tracker_eligibility,
            settings=settings,
        )
        match_overrides = MatchOverrideManager(data / "match_overrides.json", clock=clock)
        resolver = AnimeResolver(
            config,
            anilist_client=anilist,
            mal_client=mal,
            transport_factory=transport_factory,
            match_override_mgr=match_overrides,
            settings=settings,
        )
        loops = LoopPreventionManager(clock=clock)
        reconciliation = ReverseSyncManager(
            config=config,
            settings=settings,
            trakt_client=trakt,
            simkl_client=simkl,
            loop_prevention_mgr=loops,
            clock=clock,
            transport_factory=transport_factory,
            sleep=sleep,
            eligibility_policy=tracker_eligibility,
            active_viewing=playback.has_matching_viewing_for_reconciliation,
            on_progress=lambda payload: event_bus.publish("reconciliation", payload, audience="admin"),
            match_override_mgr=match_overrides,
        )
        acquisition = ArrBridgeManager(
            config=config,
            settings=settings,
            trakt_client=trakt,
            simkl_client=simkl,
            notifier_service=notifications,
            clock=clock,
            transport_factory=transport_factory,
            sleep=sleep,
        )
        logs = LogManager(config=config, attach=False, log_disclosure=incognito.log_disclosure)
        resources.callback(logs.close)
        watch_lists = WatchListManager(data / "watch_lists.json", clock=clock)
        users = UserClientManager(
            config,
            default_client=trakt,
            primary_trackers={"simkl": simkl, "anilist": anilist, "mal": mal},
            settings=settings,
            crypto=crypto,
            clock=clock,
            transport_factory=transport_factory,
            sleep=sleep,
        )
        household = HouseholdManager(config, shared_movie_matcher=watch_lists.find_shared_movie_list)
        known_usernames: list[str] = []
        if getattr(config, "CO_WATCH_USER", ""):
            known_usernames.append(config.CO_WATCH_USER)
        for rule in household.get_rules():
            if isinstance(rule, dict):
                known_usernames.extend(str(target) for target in rule.get("targets", []) if target)
        for account in auth.list_accounts():
            if isinstance(account, dict) and account.get("username"):
                known_usernames.append(str(account["username"]))
        users.migrate_legacy_token_files(known_usernames)
        queue_mgr = QueueManager(
            config.QUEUE_DB_FILE,
            clock=clock,
            sanitize_error=logs.sanitize_line,
            on_change=lambda: event_bus.publish("queue", {"action": "updated"}, audience="admin"),
        )
        return ProductionServices(
            settings=settings,
            transport_factory=transport_factory,
            sleep=resolve_sleep(sleep),
            playback=playback,
            queue=queue_mgr,
            users=users,
            household=household,
            reconciliation=reconciliation,
            notifications=notifications,
            trackers=TrackerClients(trakt, simkl, anilist, mal, tmdb, letterboxd),
            auth=auth,
            incognito=incognito,
            acquisition=acquisition,
            cloud_sync=CloudSyncManager(config, settings=settings, clock=clock, sanitize_text=logs.sanitize_line),
            cross_sync=CrossTrackerSyncManager(
                trakt_client=trakt,
                simkl_client=simkl,
                tmdb_client=tmdb,
                anilist_client=anilist,
                mal_client=mal,
                anime_resolver=resolver,
                provenance_file=data / "cross_sync_provenance.json",
                clock=clock,
                sleep=sleep,
                eligibility_policy=tracker_eligibility,
                on_progress=lambda payload: event_bus.publish("reconciliation", payload, audience="admin"),
                match_override_mgr=match_overrides,
            ),
            event_bus=event_bus,
            match_overrides=match_overrides,
            anime_resolver=resolver,
            multi_tracker=MultiTrackerManager(
                config,
                trakt_client=trakt,
                simkl_client=simkl,
                anilist_client=anilist,
                mal_client=mal,
                tmdb_client=tmdb,
                letterboxd_client=letterboxd,
                anime_resolver=resolver,
                settings=settings,
                eligibility_policy=tracker_eligibility,
                notifier_service=notifications,
                clock=clock,
                transport_factory=transport_factory,
                sleep=sleep,
                queue_mgr=queue_mgr,
            ),
            watch_lists=watch_lists,
            automation_rules=AutomationRulesManager(data / "automation_rules.json", clock=clock),
            compatibility=CompatibilityManager(clock=clock),
            digest=DigestManager(
                data / "events.json",
                config=config,
                notifier_service=notifications,
                clock=clock,
                sleep=sleep,
                project_activity=incognito.visible_activity,
            ),
            # Root capture remains the default application's responsibility. Additional
            # graphs must not install process-wide capture handlers on construction.
            logs=logs,
            loop_prevention=loops,
            analytics=AnalyticsManager(
                events_file=data / "events.json",
                stats_file=data / "stats.json",
                config=config,
                clock=clock,
                project_activity=incognito.visible_activity,
            ),
            webhook_debugger=WebhookDebugger(
                clock=clock,
                sanitize_text=logs.sanitize_line,
                project_activity=incognito.visible_activity,
                activity_session_key=incognito.activity_session_key,
                on_listener_attempt=lambda payload: event_bus.publish("webhook_listen", payload, audience="admin"),
            ),
            sonarr=SonarrClient(
                base_url=config.SONARR_URL,
                api_key=config.SONARR_API_KEY,
                config=config,
                clock=clock,
                transport_factory=transport_factory,
            ),
            radarr=RadarrClient(
                base_url=config.RADARR_URL,
                api_key=config.RADARR_API_KEY,
                config=config,
                clock=clock,
                transport_factory=transport_factory,
            ),
        )
