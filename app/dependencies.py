"""Application-owned references, without constructing production services on import."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from fastapi import FastAPI, Request

if TYPE_CHECKING:
    from app.clients.anilist_client import AniListClient
    from app.clients.kitsu_client import KitsuClient
    from app.clients.letterboxd_client import LetterboxdClient
    from app.clients.mal_client import MyAnimeListClient
    from app.clients.mdblist_client import MDBListClient
    from app.clients.serializd_client import SerializdClient
    from app.clients.simkl_client import SimklClient
    from app.clients.tmdb_client import TMDbClient
    from app.clients.trakt_client import TraktClient
    from app.services.activity_delivery import ActivityDeliveryManager
    from app.services.arr_bridge import ArrBridgeManager
    from app.services.cloud_sync_manager import CloudSyncManager
    from app.services.cowatch_manager import CowatchManager
    from app.services.cross_tracker_sync import CrossTrackerSyncManager
    from app.services.dashboard_auth_manager import DashboardAuthManager
    from app.services.incognito_manager import IncognitoManager
    from app.services.notifier import Notifier
    from app.services.playback_manager import PlaybackManager
    from app.services.queue_manager import QueueManager
    from app.services.reverse_sync_manager import ReverseSyncManager
    from app.services.settings_manager import SettingsManager
    from app.services.user_manager import UserClientManager


@dataclass(frozen=True)
class TrackerClients:
    trakt: TraktClient
    simkl: SimklClient
    anilist: AniListClient
    mal: MyAnimeListClient
    kitsu: KitsuClient
    tmdb: TMDbClient
    letterboxd: LetterboxdClient
    serializd: SerializdClient
    mdblist: MDBListClient


@dataclass
class ApplicationServices:
    """Explicit composition dependencies; domain code receives individual services."""

    settings: SettingsManager
    playback: PlaybackManager
    queue: QueueManager
    users: UserClientManager
    household: CowatchManager
    reconciliation: ReverseSyncManager
    notifications: Notifier
    trackers: TrackerClients
    auth: DashboardAuthManager
    incognito: IncognitoManager
    acquisition: ArrBridgeManager
    cloud_sync: CloudSyncManager
    cross_sync: CrossTrackerSyncManager
    # Legacy composition binds activity after its event store has been loaded.
    activity: ActivityDeliveryManager | None = None
    worker_tasks: dict[str, asyncio.Task[None]] = field(default_factory=dict)
    worker_status: dict[str, dict[str, object]] = field(default_factory=dict)
    dispatch_status: dict[str, object] = field(default_factory=dict)


def services_from_app(application: FastAPI) -> ApplicationServices:
    services = getattr(application.state, "services", None)
    if not isinstance(services, ApplicationServices):
        raise RuntimeError("Application services have not been bound")
    return services


def get_services(request: Request) -> ApplicationServices:
    """Resolve explicit HTTP dependencies from this request's application only."""
    return services_from_app(request.app)
