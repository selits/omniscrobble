"""Content Bridge and *Arr Acquisition Automation Engine for Omniscrobble.

Automatically monitors Trakt Watchlists, searches for missing movies and TV shows,
and adds them to Radarr and Sonarr with automatic quality profile and root folder assignment.
Also provides unified multi-server ecosystem observability.
"""

from __future__ import annotations

import asyncio
import logging
from functools import lru_cache
from typing import TYPE_CHECKING, Any, Optional

from app.clients.anilist_client import AniListClient
from app.clients.mal_client import MyAnimeListClient
from app.clients.overseerr_client import OverseerrClient
from app.clients.plex_api_client import PlexApiClient
from app.clients.radarr_client import RadarrClient
from app.clients.simkl_client import SimklClient
from app.clients.sonarr_client import SonarrClient
from app.clients.trakt_client import TraktClient
from app.clocks import Clock, Sleep, resolve_clock, resolve_sleep
from app.config import Config
from app.plex_parser import ParsedMedia
from app.services.list_sources import fetch_mdblist_json
from app.services.notifier import Notifier
from app.transports import TransportFactory

if TYPE_CHECKING:
    from app.clients.simkl_client import SimklClient

logger = logging.getLogger("omniscrobble.arr_bridge")
_STATUS_SNAPSHOT_TTL = 300


def project_arr_status(status: dict[str, Any]) -> dict[str, Any]:
    return {
        key: bool(status.get(key))
        for key in (
            "configured",
            "sonarr_configured",
            "sonarr_connected",
            "radarr_configured",
            "radarr_connected",
            "overseerr_configured",
            "overseerr_connected",
            "overseerr_enabled",
        )
    }


def project_ecosystem_status(status: dict[str, Any]) -> dict[str, Any]:
    services = {
        "plex": ("Plex", "Media Server"),
        "jellyfin": ("Jellyfin", "Media Server"),
        "emby": ("Emby", "Media Server"),
        "sonarr": ("Sonarr", "Acquisition"),
        "radarr": ("Radarr", "Acquisition"),
        "overseerr": ("Overseerr", "Requests"),
    }
    labels = {
        "connected": "Online",
        "available": "Ready",
        "error": "Offline",
        "disabled": "Disabled",
        "unconfigured": "Not configured",
    }
    servers = []
    for entry in status.get("servers", []):
        service_id = entry.get("id")
        if service_id not in services:
            continue
        name, category = services[service_id]
        state = entry.get("status")
        if state not in labels:
            state = "unconfigured"
        servers.append(
            {
                "id": service_id,
                "icon": service_id,
                "name": name,
                "category": category,
                "status": state,
                "badge": labels[state],
                "enabled": bool(entry.get("enabled")),
            }
        )
    return {
        "servers": servers,
        "healthy_count": sum(entry["status"] in {"available", "connected"} for entry in servers),
        "total_count": len(servers),
    }


class ArrBridgeManager:
    """Manages Trakt Watchlist -> Sonarr, Radarr & Overseerr automation and multi-server status."""

    def __init__(
        self,
        sonarr_client: Optional[SonarrClient] = None,
        radarr_client: Optional[RadarrClient] = None,
        overseerr_client: Optional[OverseerrClient] = None,
        trakt_client: Optional[TraktClient] = None,
        simkl_client: Optional[SimklClient] = None,
        notifier_service: Optional[Notifier] = None,
        *,
        config: type[Config] = Config,
        settings: Any = None,
        clock: Clock | None = None,
        transport_factory: TransportFactory | None = None,
        sleep: Sleep | None = None,
    ):
        self._transport_factory = transport_factory
        self._sleep = resolve_sleep(sleep)
        self._clock = resolve_clock(clock)
        self.config = config
        self._settings = settings
        try:
            arr_cfg = self.settings.get_arr_settings(mask=False)
            s_url = arr_cfg.get("sonarr_url", self.config.SONARR_URL)
            s_key = arr_cfg.get("sonarr_api_key", self.config.SONARR_API_KEY)
            r_url = arr_cfg.get("radarr_url", self.config.RADARR_URL)
            r_key = arr_cfg.get("radarr_api_key", self.config.RADARR_API_KEY)
            o_url = arr_cfg.get("overseerr_url", self.config.OVERSEERR_URL)
            o_key = arr_cfg.get("overseerr_api_key", self.config.OVERSEERR_API_KEY)
        except Exception:
            s_url = self.config.SONARR_URL
            s_key = self.config.SONARR_API_KEY
            r_url = self.config.RADARR_URL
            r_key = self.config.RADARR_API_KEY
            o_url = self.config.OVERSEERR_URL
            o_key = self.config.OVERSEERR_API_KEY

        self.sonarr = sonarr_client or SonarrClient(
            base_url=s_url, api_key=s_key, config=config, clock=self._clock, transport_factory=self._transport_factory
        )
        self.radarr = radarr_client or RadarrClient(
            base_url=r_url, api_key=r_key, config=config, clock=self._clock, transport_factory=self._transport_factory
        )
        self.overseerr = overseerr_client or OverseerrClient(
            base_url=o_url, api_key=o_key, transport_factory=self._transport_factory
        )
        self.trakt = trakt_client
        self.simkl = simkl_client
        if notifier_service is None:
            from app.services.notifier import notifier

            notifier_service = notifier
        self.notifier = notifier_service

        self._lock = asyncio.Lock()
        self._is_syncing: bool = False
        self._last_sync_time: Optional[float] = None
        self._last_sync_result: Optional[dict[str, Any]] = None
        self._public_arr_snapshot: tuple[float, dict[str, Any]] | None = None
        self._public_ecosystem_snapshot: tuple[float, dict[str, Any]] | None = None
        self._status_generation = 0

    @property
    def settings(self) -> Any:
        if self._settings is not None:
            return self._settings
        from app.services.settings_manager import settings_mgr

        return settings_mgr

    def update_config(
        self,
        sonarr_url: Optional[str] = None,
        sonarr_api_key: Optional[str] = None,
        radarr_url: Optional[str] = None,
        radarr_api_key: Optional[str] = None,
        overseerr_url: Optional[str] = None,
        overseerr_api_key: Optional[str] = None,
    ) -> None:
        """Update Sonarr, Radarr, and Overseerr connection parameters dynamically in-memory."""
        self.invalidate_public_status()
        if sonarr_url is not None:
            self.sonarr.base_url = sonarr_url.rstrip("/")
        if sonarr_api_key is not None:
            self.sonarr.api_key = sonarr_api_key
        if radarr_url is not None:
            self.radarr.base_url = radarr_url.rstrip("/")
        if radarr_api_key is not None:
            self.radarr.api_key = radarr_api_key
        if overseerr_url is not None:
            self.overseerr.base_url = overseerr_url.rstrip("/")
        if overseerr_api_key is not None:
            self.overseerr.api_key = overseerr_api_key

    def invalidate_public_status(self) -> None:
        self._status_generation += 1
        self._public_arr_snapshot = None
        self._public_ecosystem_snapshot = None

    def set_trakt_client(self, client: TraktClient) -> None:
        self.trakt = client

    async def lookup_media(self, media_type: str, term: str) -> list[dict[str, Any]]:
        """Search the matching Arr catalog for an interactive dashboard acquisition."""
        kind = (media_type or "").strip().lower()
        if kind == "series":
            return await self.sonarr.lookup_series(term)
        if kind == "movie":
            return await self.radarr.lookup_movie(term)
        raise ValueError("media_type must be 'series' or 'movie'")

    async def acquire_media(
        self,
        media_type: str,
        item_data: dict[str, Any],
        *,
        root_folder_path: Optional[str] = None,
        quality_profile_id: Optional[int] = None,
        monitored: bool = True,
        search_now: bool = True,
        monitor_option: str = "all",
        tags: Optional[list[int]] = None,
        minimum_availability: Optional[str] = None,
    ) -> dict[str, Any]:
        """Add a selected lookup result to Sonarr or Radarr."""
        kind = (media_type or "").strip().lower()
        if kind == "series":
            return await self.sonarr.add_series(
                item_data,
                root_folder_path=root_folder_path,
                quality_profile_id=quality_profile_id,
                monitored=monitored,
                search_for_missing_episodes=search_now,
                monitor_option=monitor_option,
                tags=tags,
            )
        if kind == "movie":
            return await self.radarr.add_movie(
                item_data,
                root_folder_path=root_folder_path,
                quality_profile_id=quality_profile_id,
                monitored=monitored,
                search_for_movie=search_now,
                tags=tags,
                minimum_availability=minimum_availability,
            )
        raise ValueError("media_type must be 'series' or 'movie'")

    def get_trakt(self) -> TraktClient:
        if self.trakt is None:
            from app.main import trakt

            self.trakt = trakt
        return self.trakt

    def _fresh_status(self, snapshot: tuple[float, dict[str, Any]] | None) -> dict[str, Any] | None:
        if snapshot is not None and 0 <= self._clock() - snapshot[0] < _STATUS_SNAPSHOT_TTL:
            return snapshot[1]
        return None

    def get_public_arr_status(self) -> dict[str, Any]:
        """Return a recent projected status without checking live connections."""
        snapshot = self._fresh_status(self._public_arr_snapshot)
        if snapshot is not None:
            return {**snapshot, "status_checked": True}
        sonarr = self.sonarr.is_configured
        radarr = self.radarr.is_configured
        overseerr = self.overseerr.is_configured
        return {
            "configured": sonarr or radarr or overseerr,
            "sonarr_configured": sonarr,
            "radarr_configured": radarr,
            "overseerr_configured": overseerr,
            "overseerr_enabled": self.settings.is_overseerr_enabled(),
            "sonarr_connected": None,
            "radarr_connected": None,
            "overseerr_connected": None,
            "status_checked": False,
        }

    def get_public_ecosystem_status(self) -> dict[str, Any]:
        """Return a recent projected health check without making outbound requests."""
        snapshot = self._fresh_status(self._public_ecosystem_snapshot)
        return {**project_ecosystem_status(snapshot or {}), "status_checked": snapshot is not None}

    async def get_status(self, demo: bool = False) -> dict[str, Any]:
        """Return status for Sonarr, Radarr, Overseerr, and watchlist automation."""
        if demo:
            return {
                "configured": True,
                "sonarr_configured": True,
                "sonarr_connected": True,
                "sonarr_version": "4.0.9",
                "sonarr_series_count": 48,
                "radarr_configured": True,
                "radarr_connected": True,
                "radarr_version": "5.9.1",
                "radarr_movies_count": 215,
                "overseerr_configured": True,
                "overseerr_connected": True,
                "overseerr_version": "1.33.2",
                "overseerr_app_name": "Overseerr",
                "overseerr_requests_count": 34,
                "overseerr_enabled": True,
                "auto_add_enabled": True,
                "search_on_add": True,
                "interval_seconds": 1800,
                "last_sync_time": self._clock() - 900,
                "is_syncing": False,
                "last_result": {
                    "added": {"movies": 1, "shows": 1},
                    "skipped": {"movies": 3, "shows": 2},
                    "items": [
                        {"title": "Dune: Part Two", "year": 2024, "type": "movie", "status": "added", "app": "Radarr"},
                        {
                            "title": "Severance",
                            "year": 2022,
                            "type": "show",
                            "status": "skipped",
                            "reason": "Already in Sonarr",
                            "app": "Sonarr",
                        },
                    ],
                },
            }

        generation = self._status_generation
        sonarr_cfg = self.sonarr.is_configured
        sonarr_conn = False
        sonarr_ver = "unknown"
        sonarr_count = 0
        if sonarr_cfg:
            s_stat = await self.sonarr.check_connection()
            sonarr_conn = s_stat.get("status") == "connected"
            sonarr_ver = s_stat.get("version", "unknown")
            if sonarr_conn:
                s_list = await self.sonarr.get_series()
                sonarr_count = len(s_list)

        radarr_cfg = self.radarr.is_configured
        radarr_conn = False
        radarr_ver = "unknown"
        radarr_count = 0
        if radarr_cfg:
            r_stat = await self.radarr.check_connection()
            radarr_conn = r_stat.get("status") == "connected"
            radarr_ver = r_stat.get("version", "unknown")
            if radarr_conn:
                r_list = await self.radarr.get_movies()
                radarr_count = len(r_list)

        overseerr_cfg = self.overseerr.is_configured
        overseerr_conn = False
        overseerr_ver = "unknown"
        overseerr_app = "Overseerr"
        overseerr_requests = 0
        if overseerr_cfg:
            o_stat = await self.overseerr.check_connection()
            overseerr_conn = o_stat.get("status") == "connected"
            overseerr_ver = o_stat.get("version", "unknown")
            overseerr_app = o_stat.get("app_name", "Overseerr")
            if overseerr_conn:
                counts = await self.overseerr.get_request_counts()
                overseerr_requests = counts.get("total", 0)

        try:
            arr_cfg = self.settings.get_arr_settings(mask=False) if self.settings is not None else {}
        except Exception:
            arr_cfg = {}

        status = {
            "configured": sonarr_cfg or radarr_cfg or overseerr_cfg,
            "sonarr_configured": sonarr_cfg,
            "sonarr_connected": sonarr_conn,
            "sonarr_version": sonarr_ver,
            "sonarr_series_count": sonarr_count,
            "radarr_configured": radarr_cfg,
            "radarr_connected": radarr_conn,
            "radarr_version": radarr_ver,
            "radarr_movies_count": radarr_count,
            "overseerr_configured": overseerr_cfg,
            "overseerr_connected": overseerr_conn,
            "overseerr_version": overseerr_ver,
            "overseerr_app_name": overseerr_app,
            "overseerr_requests_count": overseerr_requests,
            "overseerr_enabled": self.settings.is_overseerr_enabled(),
            "auto_add_enabled": bool(arr_cfg.get("auto_add_from_watchlist", self.config.AUTO_ADD_FROM_WATCHLIST)),
            "search_on_add": bool(arr_cfg.get("search_on_add", self.config.SEARCH_ON_ADD)),
            "interval_seconds": self.settings.get_arr_watchlist_interval()
            if self.settings is not None
            else self.config.ARR_WATCHLIST_INTERVAL,
            "last_sync_time": self._last_sync_time,
            "is_syncing": self._is_syncing,
            "last_result": self._last_sync_result,
        }
        if generation == self._status_generation:
            self._public_arr_snapshot = (self._clock(), project_arr_status(status))
        return status

    async def get_ecosystem_status(
        self,
        demo: bool = False,
        plex_client: Optional[PlexApiClient] = None,
        jellyfin_client: Optional[Any] = None,
        emby_client: Optional[Any] = None,
        simkl_client: Optional[SimklClient] = None,
        anilist_client: Optional[AniListClient] = None,
        mal_client: Optional[MyAnimeListClient] = None,
    ) -> dict[str, Any]:
        """Return unified ecosystem health matrix for all media and tracker integrations."""
        generation = self._status_generation
        if demo:
            servers: list[dict[str, Any]] = [
                {
                    "id": "plex",
                    "name": "Plex Media Server",
                    "category": "Media Server",
                    "status": "connected",
                    "badge": "Online",
                    "version": "1.40.5",
                    "details": "Local Server (Port 32400)",
                    "icon": "plex",
                },
                {
                    "id": "jellyfin",
                    "name": "Jellyfin",
                    "category": "Media Server",
                    "status": "available",
                    "badge": "Ready",
                    "version": "10.9.11",
                    "details": "Webhook Ingestion Active",
                    "icon": "jellyfin",
                },
                {
                    "id": "emby",
                    "name": "Emby Server",
                    "category": "Media Server",
                    "status": "available",
                    "badge": "Ready",
                    "version": "4.8.8",
                    "details": "Webhook Ingestion Active",
                    "icon": "emby",
                },
                {
                    "id": "overseerr",
                    "name": "Overseerr",
                    "category": "Requests",
                    "status": "connected",
                    "badge": "Online",
                    "version": "1.33.2",
                    "details": "34 Requests Monitored",
                    "icon": "overseerr",
                },
                {
                    "id": "sonarr",
                    "name": "Sonarr",
                    "category": "Acquisition",
                    "status": "connected",
                    "badge": "Online",
                    "version": "4.0.9",
                    "details": "48 Series Monitored",
                    "icon": "sonarr",
                },
                {
                    "id": "radarr",
                    "name": "Radarr",
                    "category": "Acquisition",
                    "status": "connected",
                    "badge": "Online",
                    "version": "5.9.1",
                    "details": "215 Movies Monitored",
                    "icon": "radarr",
                },
            ]
            for s in servers:
                s["enabled"] = True

            service_order = ["plex", "jellyfin", "emby", "overseerr", "sonarr", "radarr"]
            servers.sort(
                key=lambda s: (
                    1
                    if not s.get("enabled", True)
                    or s.get("status") == "disabled"
                    or s.get("badge") in ("Disabled", "Paused")
                    else 0,
                    service_order.index(s["id"]) if s.get("id") in service_order else 99,
                )
            )

            healthy = sum(1 for s in servers if s["status"] in ("connected", "available"))
            return {
                "servers": servers,
                "healthy_count": healthy,
                "total_count": len(servers),
            }

        # Live Ecosystem check
        servers = []

        # 1. Plex
        plex = plex_client or PlexApiClient(
            base_url=self.config.PLEX_URL, token=self.config.PLEX_TOKEN, transport_factory=self._transport_factory
        )
        if plex.is_configured():
            try:
                p_conn = await plex.check_connection()
            finally:
                if plex_client is None:
                    await plex.close()
            if p_conn.get("status") == "connected":
                servers.append(
                    {
                        "id": "plex",
                        "name": "Plex Media Server",
                        "category": "Media Server",
                        "status": "connected",
                        "badge": "Online",
                        "version": p_conn.get("version", "Active"),
                        "details": f"Server: {p_conn.get('friendly_name', 'Plex')}",
                        "icon": "plex",
                    }
                )
            else:
                servers.append(
                    {
                        "id": "plex",
                        "name": "Plex Media Server",
                        "category": "Media Server",
                        "status": "error",
                        "badge": "Offline",
                        "version": "Configured",
                        "details": p_conn.get("message", "Connection failed"),
                        "icon": "plex",
                    }
                )
        else:
            servers.append(
                {
                    "id": "plex",
                    "name": "Plex Webhook",
                    "category": "Media Server",
                    "status": "available",
                    "badge": "Listener Active",
                    "version": "Endpoint Ready",
                    "details": "/webhook (Direct API not configured)",
                    "icon": "plex",
                }
            )

        # 2. Jellyfin
        if jellyfin_client and jellyfin_client.is_configured():
            jf_conn = await jellyfin_client.check_connection()
            if jf_conn.get("status") == "connected":
                servers.append(
                    {
                        "id": "jellyfin",
                        "name": "Jellyfin",
                        "category": "Media Server",
                        "status": "connected",
                        "badge": "Online",
                        "version": jf_conn.get("version", "Active"),
                        "details": f"Server: {jf_conn.get('server_name', 'Jellyfin')}",
                        "icon": "jellyfin",
                    }
                )
            else:
                servers.append(
                    {
                        "id": "jellyfin",
                        "name": "Jellyfin",
                        "category": "Media Server",
                        "status": "error",
                        "badge": "Offline",
                        "version": "Configured",
                        "details": jf_conn.get("message", "Connection failed"),
                        "icon": "jellyfin",
                    }
                )
        else:
            servers.append(
                {
                    "id": "jellyfin",
                    "name": "Jellyfin",
                    "category": "Media Server",
                    "status": "available",
                    "badge": "Listener Active",
                    "version": "Endpoint Ready",
                    "details": "/webhook/jellyfin (Direct API not configured)",
                    "icon": "jellyfin",
                }
            )

        # 3. Emby
        if emby_client and emby_client.is_configured():
            emby_conn = await emby_client.check_connection()
            if emby_conn.get("status") == "connected":
                servers.append(
                    {
                        "id": "emby",
                        "name": "Emby Server",
                        "category": "Media Server",
                        "status": "connected",
                        "badge": "Online",
                        "version": emby_conn.get("version", "Active"),
                        "details": f"Server: {emby_conn.get('server_name', 'Emby')}",
                        "icon": "emby",
                    }
                )
            else:
                servers.append(
                    {
                        "id": "emby",
                        "name": "Emby Server",
                        "category": "Media Server",
                        "status": "error",
                        "badge": "Offline",
                        "version": "Configured",
                        "details": emby_conn.get("message", "Connection failed"),
                        "icon": "emby",
                    }
                )
        else:
            servers.append(
                {
                    "id": "emby",
                    "name": "Emby Server",
                    "category": "Media Server",
                    "status": "available",
                    "badge": "Listener Active",
                    "version": "Endpoint Ready",
                    "details": "/webhook/emby (Direct API not configured)",
                    "icon": "emby",
                }
            )

        # 4. Sonarr
        if self.sonarr.is_configured:
            s_conn = await self.sonarr.check_connection()
            if s_conn.get("status") == "connected":
                s_list = await self.sonarr.get_series()
                servers.append(
                    {
                        "id": "sonarr",
                        "name": "Sonarr",
                        "category": "Acquisition",
                        "status": "connected",
                        "badge": "Online",
                        "version": s_conn.get("version", "v4"),
                        "details": f"{len(s_list)} Series Monitored",
                        "icon": "sonarr",
                    }
                )
            else:
                servers.append(
                    {
                        "id": "sonarr",
                        "name": "Sonarr",
                        "category": "Acquisition",
                        "status": "error",
                        "badge": "Offline",
                        "version": "Configured",
                        "details": s_conn.get("message", "Connection failed"),
                        "icon": "sonarr",
                    }
                )
        else:
            servers.append(
                {
                    "id": "sonarr",
                    "name": "Sonarr",
                    "category": "Acquisition",
                    "status": "unconfigured",
                    "badge": "Disabled",
                    "version": "N/A",
                    "details": "Set SONARR_URL and SONARR_API_KEY in .env",
                    "icon": "sonarr",
                }
            )

        # 5. Radarr
        if self.radarr.is_configured:
            r_conn = await self.radarr.check_connection()
            if r_conn.get("status") == "connected":
                r_list = await self.radarr.get_movies()
                servers.append(
                    {
                        "id": "radarr",
                        "name": "Radarr",
                        "category": "Acquisition",
                        "status": "connected",
                        "badge": "Online",
                        "version": r_conn.get("version", "v5"),
                        "details": f"{len(r_list)} Movies Monitored",
                        "icon": "radarr",
                    }
                )
            else:
                servers.append(
                    {
                        "id": "radarr",
                        "name": "Radarr",
                        "category": "Acquisition",
                        "status": "error",
                        "badge": "Offline",
                        "version": "Configured",
                        "details": r_conn.get("message", "Connection failed"),
                        "icon": "radarr",
                    }
                )
        else:
            servers.append(
                {
                    "id": "radarr",
                    "name": "Radarr",
                    "category": "Acquisition",
                    "status": "unconfigured",
                    "badge": "Disabled",
                    "version": "N/A",
                    "details": "Set RADARR_URL and RADARR_API_KEY in .env",
                    "icon": "radarr",
                }
            )

        # 6. Overseerr
        if self.overseerr.is_configured:
            o_conn = await self.overseerr.check_connection()
            if o_conn.get("status") == "connected":
                counts = await self.overseerr.get_request_counts()
                app_name = o_conn.get("app_name", "Overseerr")
                servers.append(
                    {
                        "id": "overseerr",
                        "name": app_name,
                        "category": "Requests",
                        "status": "connected",
                        "badge": "Online",
                        "version": o_conn.get("version", "Active"),
                        "details": f"{counts.get('total', 0)} Requests Monitored",
                        "icon": "overseerr",
                    }
                )
            else:
                servers.append(
                    {
                        "id": "overseerr",
                        "name": "Overseerr",
                        "category": "Requests",
                        "status": "error",
                        "badge": "Offline",
                        "version": "Configured",
                        "details": o_conn.get("message", "Connection failed"),
                        "icon": "overseerr",
                    }
                )
        else:
            servers.append(
                {
                    "id": "overseerr",
                    "name": "Overseerr",
                    "category": "Requests",
                    "status": "unconfigured",
                    "badge": "Disabled",
                    "version": "N/A",
                    "details": "Set OVERSEERR_URL and OVERSEERR_API_KEY in .env",
                    "icon": "overseerr",
                }
            )

        for s in servers:
            sid = s.get("id", "")
            if sid in ("plex", "jellyfin", "emby"):
                s["enabled"] = self.settings.is_server_enabled(sid)
                if not s["enabled"]:
                    s["status"] = "disabled"
                    s["badge"] = "Disabled"
                    s["details"] = "Ingestion disabled"
            elif sid in ("sonarr", "radarr"):
                is_cfg = self.sonarr.is_configured if sid == "sonarr" else self.radarr.is_configured
                s["enabled"] = is_cfg
                if not is_cfg:
                    s["status"] = "unconfigured"
                    s["badge"] = "Disabled"
            elif sid == "overseerr":
                is_cfg = self.overseerr.is_configured
                is_en = is_cfg and self.settings.is_overseerr_enabled()
                s["enabled"] = is_en
                if not is_cfg:
                    s["status"] = "unconfigured"
                    s["badge"] = "Disabled"
                elif not self.settings.is_overseerr_enabled():
                    s["status"] = "disabled"
                    s["badge"] = "Disabled"
                    s["details"] = "Request routing paused"
            else:
                s["enabled"] = True

        service_order = ["plex", "jellyfin", "emby", "overseerr", "sonarr", "radarr"]

        def _is_ecosystem_disabled(srv: dict[str, Any]) -> bool:
            return (
                not srv.get("enabled", True)
                or srv.get("status") == "disabled"
                or srv.get("badge") in ("Disabled", "Paused")
            )

        servers.sort(
            key=lambda s: (
                1 if _is_ecosystem_disabled(s) else 0,
                service_order.index(s["id"]) if s.get("id") in service_order else 99,
            )
        )

        healthy = sum(1 for s in servers if s["status"] in ("connected", "available"))
        status = {
            "servers": servers,
            "healthy_count": healthy,
            "total_count": len(servers),
        }
        if generation == self._status_generation:
            self._public_ecosystem_snapshot = (self._clock(), project_ecosystem_status(status))
        return status

    @staticmethod
    def _dedup_key(media_type: str, title: str, year: Any, ids: dict[str, Any]) -> str:
        for provider in ("tmdb", "tvdb", "imdb"):
            val = ids.get(provider)
            if val is not None and str(val).strip():
                return f"{media_type}:{provider}:{str(val).strip().lower()}"
        return f"{media_type}:title:{title.strip().lower()}:{year or ''}"

    async def _collect_watchlist_items(
        self, sources: list[dict[str, Any]]
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
        """Collect and deduplicate movie/show items across enabled Content Bridge list sources."""
        trakt = self.get_trakt()
        movies: list[dict[str, Any]] = []
        shows: list[dict[str, Any]] = []
        seen_movies: set[str] = set()
        seen_shows: set[str] = set()
        errors: list[str] = []

        def _append_movie(title: str, year: Any, ids: dict[str, Any], source: dict[str, Any]) -> None:
            clean_title = title.strip()
            if not clean_title:
                return
            key = self._dedup_key("movie", clean_title, year, ids)
            if key in seen_movies:
                return
            seen_movies.add(key)
            movies.append({"movie": {"title": clean_title, "year": year, "ids": dict(ids)}, "_source": source})

        def _append_show(title: str, year: Any, ids: dict[str, Any], source: dict[str, Any]) -> None:
            clean_title = title.strip()
            if not clean_title:
                return
            key = self._dedup_key("show", clean_title, year, ids)
            if key in seen_shows:
                return
            seen_shows.add(key)
            shows.append({"show": {"title": clean_title, "year": year, "ids": dict(ids)}, "_source": source})

        for source in sources:
            src_type = str(source.get("source_type") or "")
            src_name = str(source.get("name") or src_type)
            try:
                if src_type == "trakt_watchlist":
                    if not trakt.is_authenticated():
                        continue
                    for item in await trakt.get_watchlist("movies"):
                        m = item.get("movie") or {}
                        _append_movie(str(m.get("title") or ""), m.get("year"), dict(m.get("ids") or {}), source)
                    for item in await trakt.get_watchlist("shows"):
                        s = item.get("show") or {}
                        _append_show(str(s.get("title") or ""), s.get("year"), dict(s.get("ids") or {}), source)
                elif src_type == "trakt_list":
                    if not trakt.is_authenticated():
                        continue
                    slug = str(source.get("list_slug") or "").strip()
                    owner = str(source.get("username") or "").strip() or None
                    for item in await trakt.get_list_items(slug, "movies", username=owner):
                        m = item.get("movie") or {}
                        _append_movie(str(m.get("title") or ""), m.get("year"), dict(m.get("ids") or {}), source)
                    for item in await trakt.get_list_items(slug, "shows", username=owner):
                        s = item.get("show") or {}
                        _append_show(str(s.get("title") or ""), s.get("year"), dict(s.get("ids") or {}), source)
                elif src_type == "simkl_watchlist":
                    if self.simkl is None or not self.simkl.is_authenticated():
                        continue
                    for item in await self.simkl.get_watchlist("movies"):
                        m = item.get("movie") or item
                        _append_movie(str(m.get("title") or ""), m.get("year"), dict(m.get("ids") or {}), source)
                    for item in await self.simkl.get_watchlist("shows"):
                        s = item.get("show") or item
                        _append_show(str(s.get("title") or ""), s.get("year"), dict(s.get("ids") or {}), source)
                    for item in await self.simkl.get_watchlist("anime"):
                        a = item.get("show") or item.get("anime") or item
                        _append_show(str(a.get("title") or ""), a.get("year"), dict(a.get("ids") or {}), source)
                elif src_type == "mdblist_url":
                    url = str(source.get("url") or "").strip()
                    for item in await fetch_mdblist_json(url, transport_factory=self._transport_factory):
                        if item.get("media_type") == "show":
                            _append_show(
                                str(item.get("title") or ""), item.get("year"), dict(item.get("ids") or {}), source
                            )
                        else:
                            _append_movie(
                                str(item.get("title") or ""), item.get("year"), dict(item.get("ids") or {}), source
                            )
            except Exception as exc:
                logger.warning("List source '%s' (%s) failed: %s", src_name, src_type, type(exc).__name__)
                errors.append(f"List source '{src_name}' failed: {type(exc).__name__}")
        return movies, shows, errors

    async def sync_watchlist(self, demo: bool = False) -> dict[str, Any]:
        """Poll user's Trakt Watchlist and add missing items to Sonarr and Radarr."""
        if demo:
            await self._sleep(0.05)
            self._last_sync_time = self._clock()
            self._last_sync_result = {
                "timestamp": self._last_sync_time,
                "added": {"movies": 1, "shows": 1},
                "skipped": {"movies": 2, "shows": 2},
                "errors": [],
                "items": [
                    {
                        "title": "Gladiator II",
                        "year": 2024,
                        "type": "movie",
                        "status": "added",
                        "app": "Radarr",
                        "search_triggered": True,
                    },
                    {
                        "title": "Dune: Part Two",
                        "year": 2024,
                        "type": "movie",
                        "status": "skipped",
                        "reason": "Already in Radarr",
                        "app": "Radarr",
                    },
                    {
                        "title": "Alien: Earth",
                        "year": 2025,
                        "type": "show",
                        "status": "added",
                        "app": "Sonarr",
                        "search_triggered": True,
                    },
                    {
                        "title": "Severance",
                        "year": 2022,
                        "type": "show",
                        "status": "skipped",
                        "reason": "Already in Sonarr",
                        "app": "Sonarr",
                    },
                ],
            }
            return self._last_sync_result

        trakt = self.get_trakt()
        configured_sources = (
            self.settings.get_arr_list_sources() if hasattr(self.settings, "get_arr_list_sources") else []
        )
        active_sources = (
            [s for s in configured_sources if s.get("enabled", True)]
            if configured_sources
            else [
                {
                    "id": "default-trakt-watchlist",
                    "source_type": "trakt_watchlist",
                    "name": "Trakt Watchlist",
                    "enabled": True,
                }
            ]
        )
        non_trakt_sources = [s for s in active_sources if s.get("source_type") not in {"trakt_watchlist", "trakt_list"}]
        if active_sources and not non_trakt_sources and not trakt.is_authenticated():
            return {
                "success": False,
                "error": "Trakt is not authenticated. Please authorize via /auth.",
            }

        async with self._lock:
            self._is_syncing = True
            added_movies: list[dict[str, Any]] = []
            skipped_movies: list[dict[str, Any]] = []
            added_shows: list[dict[str, Any]] = []
            skipped_shows: list[dict[str, Any]] = []
            errors: list[str] = []
            items_summary: list[dict[str, Any]] = []

            try:
                watchlist_movies, watchlist_shows, source_errors = await self._collect_watchlist_items(active_sources)
                errors.extend(source_errors)
                overseerr_active = self.settings.is_overseerr_enabled() and self.overseerr.is_configured

                if overseerr_active:
                    # ------------------- 1. Movies -> Overseerr -------------------
                    try:
                        for item in watchlist_movies:
                            movie_data = item.get("movie", {})
                            title = movie_data.get("title", "")
                            year = movie_data.get("year")
                            ids = movie_data.get("ids", {})
                            tmdb_id = ids.get("tmdb")

                            if not title:
                                continue

                            if not tmdb_id:
                                search_results = await self.overseerr.search(title)
                                for res in search_results:
                                    if res.get("mediaType") == "movie":
                                        tmdb_id = res.get("id")
                                        break

                            if not tmdb_id:
                                errors.append(f"Could not resolve TMDB ID for movie: {title}")
                                items_summary.append(
                                    {
                                        "title": title,
                                        "year": year,
                                        "type": "movie",
                                        "status": "error",
                                        "reason": "Missing TMDB ID for Overseerr",
                                        "app": "Overseerr",
                                    }
                                )
                                continue

                            has_m = await self.overseerr.has_media("movie", int(tmdb_id))
                            if has_m:
                                skipped_movies.append({"title": title, "year": year})
                                items_summary.append(
                                    {
                                        "title": title,
                                        "year": year,
                                        "type": "movie",
                                        "status": "skipped",
                                        "reason": "Already in Overseerr",
                                        "app": "Overseerr",
                                    }
                                )
                                continue

                            req_res = await self.overseerr.request_media("movie", int(tmdb_id))
                            if req_res.get("success"):
                                if req_res.get("skipped"):
                                    skipped_movies.append({"title": title, "year": year})
                                    items_summary.append(
                                        {
                                            "title": title,
                                            "year": year,
                                            "type": "movie",
                                            "status": "skipped",
                                            "reason": req_res.get("reason", "Already requested"),
                                            "app": "Overseerr",
                                        }
                                    )
                                else:
                                    added_movies.append({"title": title, "year": year})
                                    items_summary.append(
                                        {
                                            "title": title,
                                            "year": year,
                                            "type": "movie",
                                            "status": "added",
                                            "app": "Overseerr",
                                        }
                                    )
                                    logger.info(
                                        f"Requested movie '{title}' ({year}) via Overseerr from Trakt Watchlist"
                                    )
                                    if self.config.ARR_NOTIFY_ON_ADD:
                                        try:
                                            p_media = ParsedMedia(
                                                event="overseerr.add",
                                                username="Overseerr",
                                                media_type="movie",
                                                title=title,
                                                year=year,
                                                ids=ids,
                                            )
                                            await self.notifier.dispatch(p_media, "arr_add")
                                        except Exception as notify_err:
                                            logger.warning(f"Error sending add notification: {notify_err}")
                            else:
                                err_msg = req_res.get("error", "Unknown error")
                                errors.append(f"Overseerr request failed for '{title}': {err_msg}")
                                items_summary.append(
                                    {
                                        "title": title,
                                        "year": year,
                                        "type": "movie",
                                        "status": "error",
                                        "reason": err_msg,
                                        "app": "Overseerr",
                                    }
                                )
                    except Exception as e:
                        logger.error(f"Error processing movies watchlist in Overseerr: {e}")
                        errors.append(f"Overseerr movies watchlist sync error: {e}")

                    # ------------------- 2. TV Shows -> Overseerr -------------------
                    try:
                        for item in watchlist_shows:
                            show_data = item.get("show", {})
                            title = show_data.get("title", "")
                            year = show_data.get("year")
                            ids = show_data.get("ids", {})
                            tmdb_id = ids.get("tmdb")

                            if not title:
                                continue

                            if not tmdb_id:
                                search_results = await self.overseerr.search(title)
                                for res in search_results:
                                    if res.get("mediaType") == "tv":
                                        tmdb_id = res.get("id")
                                        break

                            if not tmdb_id:
                                errors.append(f"Could not resolve TMDB ID for show: {title}")
                                items_summary.append(
                                    {
                                        "title": title,
                                        "year": year,
                                        "type": "show",
                                        "status": "error",
                                        "reason": "Missing TMDB ID for Overseerr",
                                        "app": "Overseerr",
                                    }
                                )
                                continue

                            has_s = await self.overseerr.has_media("tv", int(tmdb_id))
                            if has_s:
                                skipped_shows.append({"title": title, "year": year})
                                items_summary.append(
                                    {
                                        "title": title,
                                        "year": year,
                                        "type": "show",
                                        "status": "skipped",
                                        "reason": "Already in Overseerr",
                                        "app": "Overseerr",
                                    }
                                )
                                continue

                            req_res = await self.overseerr.request_media("tv", int(tmdb_id), seasons="all")
                            if req_res.get("success"):
                                if req_res.get("skipped"):
                                    skipped_shows.append({"title": title, "year": year})
                                    items_summary.append(
                                        {
                                            "title": title,
                                            "year": year,
                                            "type": "show",
                                            "status": "skipped",
                                            "reason": req_res.get("reason", "Already requested"),
                                            "app": "Overseerr",
                                        }
                                    )
                                else:
                                    added_shows.append({"title": title, "year": year})
                                    items_summary.append(
                                        {
                                            "title": title,
                                            "year": year,
                                            "type": "show",
                                            "status": "added",
                                            "app": "Overseerr",
                                        }
                                    )
                                    logger.info(f"Requested show '{title}' ({year}) via Overseerr from Trakt Watchlist")
                                    if self.config.ARR_NOTIFY_ON_ADD:
                                        try:
                                            p_media = ParsedMedia(
                                                event="overseerr.add",
                                                username="Overseerr",
                                                media_type="show",
                                                title=title,
                                                show_title=title,
                                                show_year=year,
                                                ids=ids,
                                            )
                                            await self.notifier.dispatch(p_media, "arr_add")
                                        except Exception as notify_err:
                                            logger.warning(f"Error sending add notification: {notify_err}")
                            else:
                                err_msg = req_res.get("error", "Unknown error")
                                errors.append(f"Overseerr request failed for '{title}': {err_msg}")
                                items_summary.append(
                                    {
                                        "title": title,
                                        "year": year,
                                        "type": "show",
                                        "status": "error",
                                        "reason": err_msg,
                                        "app": "Overseerr",
                                    }
                                )
                    except Exception as e:
                        logger.error(f"Error processing shows watchlist in Overseerr: {e}")
                        errors.append(f"Overseerr shows watchlist sync error: {e}")

                else:
                    try:
                        arr_cfg = self.settings.get_arr_settings(mask=False) if self.settings is not None else {}
                    except Exception:
                        arr_cfg = {}
                    search_on_add = bool(arr_cfg.get("search_on_add", self.config.SEARCH_ON_ADD))

                    # ------------------- 1. Movies -> Radarr -------------------
                    if self.radarr.is_configured:
                        try:
                            for item in watchlist_movies:
                                movie_data = item.get("movie", {})
                                title = movie_data.get("title", "")
                                year = movie_data.get("year")
                                ids = movie_data.get("ids", {})
                                tmdb_id = ids.get("tmdb")
                                imdb_id = ids.get("imdb")

                                if not title:
                                    continue

                                # Check if already exists in Radarr
                                exists = await self.radarr.has_movie(tmdb_id=tmdb_id, imdb_id=imdb_id, title=title)
                                if exists:
                                    skipped_movies.append({"title": title, "year": year})
                                    items_summary.append(
                                        {
                                            "title": title,
                                            "year": year,
                                            "type": "movie",
                                            "status": "skipped",
                                            "reason": "Already in Radarr",
                                            "app": "Radarr",
                                        }
                                    )
                                    continue

                                # Lookup in Radarr to get full metadata structure
                                lookup_term = (
                                    f"tmdb:{tmdb_id}" if tmdb_id else (f"imdb:{imdb_id}" if imdb_id else title)
                                )
                                candidates = await self.radarr.lookup_movie(lookup_term)
                                if not candidates and title:
                                    candidates = await self.radarr.lookup_movie(title)

                                if not candidates:
                                    errors.append(f"Radarr lookup found no results for movie: {title}")
                                    items_summary.append(
                                        {
                                            "title": title,
                                            "year": year,
                                            "type": "movie",
                                            "status": "error",
                                            "reason": "Lookup failed in Radarr",
                                            "app": "Radarr",
                                        }
                                    )
                                    continue

                                # Pick best candidate matching tmdbId or title
                                selected = candidates[0]
                                if tmdb_id:
                                    for c in candidates:
                                        if c.get("tmdbId") and int(c["tmdbId"]) == int(tmdb_id):
                                            selected = c
                                            break

                                # Add to Radarr
                                route = item.get("_source") or {}
                                add_res = await self.radarr.add_movie(
                                    selected,
                                    root_folder_path=route.get("root_folder") or arr_cfg.get("radarr_root_folder"),
                                    quality_profile_id=(
                                        route.get("quality_profile_id") or arr_cfg.get("radarr_quality_profile_id")
                                    ),
                                    search_for_movie=search_on_add,
                                    tags=route.get("tags") or None,
                                )
                                if add_res.get("success"):
                                    added_movies.append({"title": title, "year": year})
                                    items_summary.append(
                                        {
                                            "title": title,
                                            "year": year,
                                            "type": "movie",
                                            "status": "added",
                                            "app": "Radarr",
                                            "search_triggered": search_on_add,
                                        }
                                    )
                                    logger.info(f"Added movie '{title}' ({year}) to Radarr from Trakt Watchlist")

                                    # Send push alert if enabled
                                    if self.config.ARR_NOTIFY_ON_ADD:
                                        try:
                                            p_media = ParsedMedia(
                                                event="radarr.add",
                                                username="Radarr",
                                                media_type="movie",
                                                title=title,
                                                year=year,
                                                ids=ids,
                                            )
                                            await self.notifier.dispatch(p_media, "arr_add")
                                        except Exception as notify_err:
                                            logger.warning(f"Error sending add notification: {notify_err}")
                                else:
                                    err_msg = add_res.get("error", "Unknown add error")
                                    errors.append(f"Failed to add '{title}' to Radarr: {err_msg}")
                                    items_summary.append(
                                        {
                                            "title": title,
                                            "year": year,
                                            "type": "movie",
                                            "status": "error",
                                            "reason": err_msg,
                                            "app": "Radarr",
                                        }
                                    )
                        except Exception as e:
                            logger.error(f"Error processing movies watchlist in Radarr: {e}")
                            errors.append(f"Movies Watchlist sync error: {e}")

                    # ------------------- 2. TV Shows -> Sonarr -------------------
                    if self.sonarr.is_configured:
                        try:
                            for item in watchlist_shows:
                                show_data = item.get("show", {})
                                title = show_data.get("title", "")
                                year = show_data.get("year")
                                ids = show_data.get("ids", {})
                                tvdb_id = ids.get("tvdb")
                                imdb_id = ids.get("imdb")

                                if not title:
                                    continue

                                # Check if already exists in Sonarr
                                exists = await self.sonarr.has_series(tvdb_id=tvdb_id, imdb_id=imdb_id, title=title)
                                if exists:
                                    skipped_shows.append({"title": title, "year": year})
                                    items_summary.append(
                                        {
                                            "title": title,
                                            "year": year,
                                            "type": "show",
                                            "status": "skipped",
                                            "reason": "Already in Sonarr",
                                            "app": "Sonarr",
                                        }
                                    )
                                    continue

                                # Lookup in Sonarr to get full series metadata structure
                                lookup_term = (
                                    f"tvdb:{tvdb_id}" if tvdb_id else (f"imdb:{imdb_id}" if imdb_id else title)
                                )
                                candidates = await self.sonarr.lookup_series(lookup_term)
                                if not candidates and title:
                                    candidates = await self.sonarr.lookup_series(title)

                                if not candidates:
                                    errors.append(f"Sonarr lookup found no results for show: {title}")
                                    items_summary.append(
                                        {
                                            "title": title,
                                            "year": year,
                                            "type": "show",
                                            "status": "error",
                                            "reason": "Lookup failed in Sonarr",
                                            "app": "Sonarr",
                                        }
                                    )
                                    continue

                                selected = candidates[0]
                                if tvdb_id:
                                    for c in candidates:
                                        if c.get("tvdbId") and int(c["tvdbId"]) == int(tvdb_id):
                                            selected = c
                                            break

                                # Add to Sonarr
                                route = item.get("_source") or {}
                                add_res = await self.sonarr.add_series(
                                    selected,
                                    root_folder_path=route.get("root_folder") or arr_cfg.get("sonarr_root_folder"),
                                    quality_profile_id=(
                                        route.get("quality_profile_id") or arr_cfg.get("sonarr_quality_profile_id")
                                    ),
                                    search_for_missing_episodes=search_on_add,
                                    tags=route.get("tags") or None,
                                )
                                if add_res.get("success"):
                                    added_shows.append({"title": title, "year": year})
                                    items_summary.append(
                                        {
                                            "title": title,
                                            "year": year,
                                            "type": "show",
                                            "status": "added",
                                            "app": "Sonarr",
                                            "search_triggered": search_on_add,
                                        }
                                    )
                                    logger.info(f"Added TV show '{title}' ({year}) to Sonarr from Trakt Watchlist")

                                    # Send push alert if enabled
                                    if self.config.ARR_NOTIFY_ON_ADD:
                                        try:
                                            p_media = ParsedMedia(
                                                event="sonarr.add",
                                                username="Sonarr",
                                                media_type="show",
                                                title=title,
                                                show_title=title,
                                                show_year=year,
                                                ids=ids,
                                            )
                                            await self.notifier.dispatch(p_media, "arr_add")
                                        except Exception as notify_err:
                                            logger.warning(f"Error sending add notification: {notify_err}")
                                else:
                                    err_msg = add_res.get("error", "Unknown add error")
                                    errors.append(f"Failed to add '{title}' to Sonarr: {err_msg}")
                                    items_summary.append(
                                        {
                                            "title": title,
                                            "year": year,
                                            "type": "show",
                                            "status": "error",
                                            "reason": err_msg,
                                            "app": "Sonarr",
                                        }
                                    )
                        except Exception as e:
                            logger.error(f"Error processing shows watchlist in Sonarr: {e}")
                            errors.append(f"Shows Watchlist sync error: {e}")

                self._last_sync_time = self._clock()
                self._last_sync_result = {
                    "timestamp": self._last_sync_time,
                    "added": {"movies": len(added_movies), "shows": len(added_shows)},
                    "skipped": {"movies": len(skipped_movies), "shows": len(skipped_shows)},
                    "errors": errors,
                    "items": items_summary,
                }
                return self._last_sync_result
            finally:
                self._is_syncing = False


@lru_cache(maxsize=1)
def _legacy_default() -> ArrBridgeManager:
    """Construct the compatibility default only when explicitly requested."""
    Config.ensure_environment()
    return ArrBridgeManager()


def __getattr__(name: str) -> Any:
    if name == "arr_bridge":
        return _legacy_default()
    raise AttributeError(name)
