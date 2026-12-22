"""Two-Way Library Reconciliation and Reverse Sync Engine for Omniscrobble.

Matches watched history and ratings between media servers (Plex, Jellyfin, Emby) and Trakt,
detects discrepancies, and executes selective or automated bi-directional synchronization
while suppressing webhook echo loops.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
from collections.abc import Callable
from functools import lru_cache
from typing import TYPE_CHECKING, Any, Literal, Optional

from app.clients.emby_api_client import EmbyApiClient
from app.clients.jellyfin_api_client import JellyfinApiClient
from app.clients.plex_api_client import PlexApiClient
from app.clients.trakt_client import TraktClient
from app.clocks import Clock, Sleep, resolve_clock, resolve_sleep
from app.config import Config
from app.media_identity import echo_keys, identifier
from app.plex_parser import ParsedMedia
from app.services.demo_manager import DemoManager
from app.services.eligibility import EligibilityDecision, EligibilityPolicy, MediaSendHeld, send_with_eligibility
from app.services.loop_prevention import LoopPreventionManager
from app.services.result_normalizer import (
    RetryDisposition,
    delivery_outcome,
    normalize_result,
    trakt_history_result,
    trakt_rating_result,
)
from app.services.server_reconciliation import (
    SimklLibrary,
    TraktLibrary,
    compare_media_servers,
    normalize_server_pair,
    simkl_history_payload,
    simkl_rating_payload,
    trakt_history_payload,
    trakt_rating_payload,
)
from app.services.tracker_reconciliation import extract_simkl_items
from app.transports import TransportFactory

if TYPE_CHECKING:
    from app.clients.simkl_client import SimklClient
    from app.services.match_override_manager import MatchOverrideManager

logger = logging.getLogger("omniscrobble.reverse_sync")

ReconcileMode = Literal["server_to_trakt", "server_to_simkl", "server_to_server"]
_TRAKT_ACTIONS = {"sync_to_trakt", "sync_rating_to_trakt"}
_SIMKL_ACTIONS = {"sync_to_simkl", "sync_rating_to_simkl"}
_TRACKER_ACTIONS = _TRAKT_ACTIONS | _SIMKL_ACTIONS


def reconciliation_direction_matches(action: str, direction: str, *, item: dict[str, Any] | None = None) -> bool:
    """Use the same direction filter in preview and apply."""
    if direction in ("source_to_target", "target_to_source"):
        return item is not None and item.get("direction") == direction
    if direction in ("trakt_to_plex", "trakt_to_server", "simkl_to_server", "tracker_to_server"):
        return action not in _TRACKER_ACTIONS and action.startswith(("mark_", "sync_rating_to_"))
    if direction in ("plex_to_trakt", "server_to_trakt", "server_to_simkl", "server_to_tracker"):
        return action in _TRACKER_ACTIONS
    return True


class ReverseSyncManager:
    """Manages two-way watched status and ratings reconciliation across media servers."""

    def __init__(
        self,
        plex_client: Optional[PlexApiClient] = None,
        jellyfin_client: Optional[JellyfinApiClient] = None,
        emby_client: Optional[EmbyApiClient] = None,
        trakt_client: Optional[TraktClient] = None,
        simkl_client: Optional[SimklClient] = None,
        loop_prevention_mgr: Optional[LoopPreventionManager] = None,
        *,
        config: type[Config] = Config,
        settings: Any = None,
        clock: Clock | None = None,
        transport_factory: TransportFactory | None = None,
        sleep: Sleep | None = None,
        eligibility_policy: EligibilityPolicy | None = None,
        active_viewing: Callable[[ParsedMedia, str | None], bool] | None = None,
        on_progress: Callable[[dict[str, Any]], Any] | None = None,
        match_override_mgr: MatchOverrideManager | None = None,
    ):
        self._transport_factory = transport_factory
        self._sleep = resolve_sleep(sleep)
        self._clock = resolve_clock(clock)
        self.config = config
        self._settings = settings
        self._active_viewing = active_viewing
        self._on_progress = on_progress
        self.match_override_mgr = match_override_mgr
        self.eligibility = eligibility_policy or EligibilityPolicy(
            media_filter=self.settings.is_media_allowed,
            tracker_enabled=lambda tracker: self.settings.is_tracker_enabled(tracker),
        )
        recon = self.settings.get_reconciliation_settings(mask_token=False)

        self.plex = plex_client or PlexApiClient(
            base_url=recon.get("plex_url", self.config.PLEX_URL),
            token=recon.get("plex_token", self.config.PLEX_TOKEN),
            transport_factory=self._transport_factory,
        )
        self.jellyfin = jellyfin_client or JellyfinApiClient(
            base_url=recon.get("jellyfin_url", self.config.JELLYFIN_URL),
            token=recon.get("jellyfin_token", self.config.JELLYFIN_TOKEN),
            user_id=recon.get("jellyfin_user_id") or self.config.JELLYFIN_USER_ID,
            transport_factory=self._transport_factory,
        )
        self.emby = emby_client or EmbyApiClient(
            base_url=recon.get("emby_url", self.config.EMBY_URL),
            token=recon.get("emby_token", self.config.EMBY_TOKEN),
            user_id=recon.get("emby_user_id") or self.config.EMBY_USER_ID,
            transport_factory=self._transport_factory,
        )

        self.trakt = trakt_client
        self.simkl = simkl_client
        self.loop_prevention = loop_prevention_mgr or LoopPreventionManager(clock=self._clock)
        self.demo_mgr = DemoManager(clock=self._clock)

        self._lock = asyncio.Lock()
        self._is_scanning: bool = False
        self._is_syncing: bool = False
        self._last_scan_time: Optional[float] = None
        self._last_sync_time: Optional[float] = None
        self._last_diff: list[dict[str, Any]] = []
        self._last_simkl_diff: list[dict[str, Any]] = []
        self._last_s2s_diff: list[dict[str, Any]] = []
        self._last_scan_warnings: list[str] = []
        self._scan_generation = 0

        self._sync_progress: dict[str, Any] = {
            "total": 0,
            "current": 0,
            "success": 0,
            "failed": 0,
            "skipped": 0,
            "discovered": 0,
            "remaining": 0,
            "elapsed_seconds": 0.0,
            "in_progress": False,
            "status": "idle",
            "message": "",
        }

    def _notify_progress(self) -> None:
        if self._on_progress is None:
            return
        self._on_progress(
            {
                "mode": "reconcile",
                "status": str(self._sync_progress.get("status") or "idle"),
                "in_progress": bool(self._sync_progress.get("in_progress")),
                "processed": int(self._sync_progress.get("current") or 0),
                "total": int(self._sync_progress.get("total") or 0),
            }
        )

    @property
    def settings(self) -> Any:
        if self._settings is not None:
            return self._settings
        from app.services.settings_manager import settings_mgr

        return settings_mgr

    def get_server_client(self, server: Optional[str] = None) -> Any:
        """Return the API client corresponding to the specified server name."""
        if server:
            target = server.lower().strip()
            if target == "jellyfin":
                return self.jellyfin
            elif target == "emby":
                return self.emby
            return self.plex

        recon = self.settings.get_reconciliation_settings(mask_token=False)
        target = (recon.get("server_type", "plex") or "plex").lower().strip()
        candidate = self.jellyfin if target == "jellyfin" else self.emby if target == "emby" else self.plex
        if candidate.is_configured():
            return candidate

        # Fallback to configured client if candidate is not configured
        if self.plex.is_configured():
            return self.plex
        if self.jellyfin.is_configured():
            return self.jellyfin
        if self.emby.is_configured():
            return self.emby

        return candidate

    def _reconciliation_media(self, item: dict[str, Any], server: str) -> ParsedMedia:
        """Build the policy view available from a persisted discrepancy record."""
        media_type = str(item.get("media_type") or item.get("type") or "movie").lower()
        if media_type not in {"movie", "episode", "show"}:
            media_type = "movie"
        rating_key = (
            identifier(item.get("origin_rating_key") or item.get("rating_key"))
            if item.get("mode") == "server_to_server"
            else identifier(item.get("rating_key"))
        )
        return ParsedMedia(
            event="reconciliation",
            username="",
            media_type=media_type,
            rating_key=rating_key,
            server_type=server,
            title=str(item.get("title") or ""),
            show_title=item.get("series_title"),
            show_year=item.get("series_year"),
            year=item.get("year"),
            season=item.get("season"),
            episode=item.get("episode"),
            library_section_title=item.get("library_section_title"),
            duration_ms=item.get("duration_ms"),
            file_path=item.get("file_path"),
            ids=dict(item.get("ids") or {}),
            show_ids=dict(item.get("series_ids") or {}),
        )

    def update_config(
        self,
        server: Optional[str] = None,
        plex_url: Optional[str] = None,
        plex_token: Optional[str] = None,
        jellyfin_url: Optional[str] = None,
        jellyfin_token: Optional[str] = None,
        jellyfin_user_id: Optional[str] = None,
        emby_url: Optional[str] = None,
        emby_token: Optional[str] = None,
        emby_user_id: Optional[str] = None,
    ) -> None:
        """Dynamically reconfigure media server credentials in-memory."""
        self._scan_generation += 1
        self._last_diff = []
        self._last_s2s_diff = []
        self._last_scan_warnings = []
        if plex_url is not None:
            self.plex.base_url = plex_url.rstrip("/")
        if plex_token is not None:
            self.plex.token = plex_token

        if jellyfin_url is not None:
            self.jellyfin.base_url = jellyfin_url.rstrip("/")
        if jellyfin_token is not None:
            self.jellyfin.token = jellyfin_token
        if jellyfin_user_id is not None:
            self.jellyfin.user_id = jellyfin_user_id

        if emby_url is not None:
            self.emby.base_url = emby_url.rstrip("/")
        if emby_token is not None:
            self.emby.token = emby_token
        if emby_user_id is not None:
            self.emby.user_id = emby_user_id

        logger.info(
            "ReverseSyncManager reconfigured in-memory: plex=%s, jellyfin=%s, emby=%s",
            self.plex.is_configured(),
            self.jellyfin.is_configured(),
            self.emby.is_configured(),
        )

    async def test_connection(
        self,
        server: str = "plex",
        url: Optional[str] = None,
        token: Optional[str] = None,
        user_id: Optional[str] = None,
    ) -> dict[str, Any]:
        """Test connection to specified media server with provided or active credentials."""
        srv = (server or "plex").lower().strip()
        test_client: Any
        if srv == "jellyfin":
            target_url = (url if url is not None else self.jellyfin.base_url or "").rstrip("/")
            target_token = token if token is not None else (self.jellyfin.token or "")
            target_user = user_id if user_id is not None else self.jellyfin.user_id
            if not target_url or not target_token:
                return {"status": "unconfigured", "message": "Jellyfin URL and token/API key are required"}
            test_client = JellyfinApiClient(
                base_url=target_url, token=target_token, user_id=target_user, transport_factory=self._transport_factory
            )
        elif srv == "emby":
            target_url = (url if url is not None else self.emby.base_url or "").rstrip("/")
            target_token = token if token is not None else (self.emby.token or "")
            target_user = user_id if user_id is not None else self.emby.user_id
            if not target_url or not target_token:
                return {"status": "unconfigured", "message": "Emby URL and token/API key are required"}
            test_client = EmbyApiClient(
                base_url=target_url, token=target_token, user_id=target_user, transport_factory=self._transport_factory
            )
        else:
            target_url = (url if url is not None else self.plex.base_url or "").rstrip("/")
            target_token = token if token is not None else (self.plex.token or "")
            if not target_url or not target_token:
                return {"status": "unconfigured", "message": "Plex URL and token are required"}
            test_client = PlexApiClient(
                base_url=target_url, token=target_token, transport_factory=self._transport_factory
            )

        if target_url and not target_url.startswith(("http://", "https://")):
            # Defense-in-depth guard for direct service callers;
            # the HTTP endpoint (main.py) also validates and raises HTTP 400 first.
            return {"status": "error", "message": "Server URL must start with http:// or https://"}

        try:
            result: dict[str, Any] = await test_client.check_connection()
            return result
        finally:
            await test_client.close()

    def set_trakt_client(self, client: TraktClient) -> None:
        self.trakt = client

    def get_trakt(self) -> TraktClient:
        if self.trakt is None:
            from app.main import trakt

            self.trakt = trakt
        return self.trakt

    def is_configured(self, demo: bool = False, server: Optional[str] = None) -> bool:
        """Return True if media server direct connection and Trakt are ready."""
        if demo:
            return True
        if server:
            client = self.get_server_client(server)
            return client.is_configured() and self.get_trakt().is_authenticated()
        any_server_cfg = self.plex.is_configured() or self.jellyfin.is_configured() or self.emby.is_configured()
        return any_server_cfg and self.get_trakt().is_authenticated()

    def is_server_to_server_configured(self, source_server: str, target_server: str) -> bool:
        """Return True if both distinct media servers are configured (independent of Trakt)."""
        try:
            source, target = normalize_server_pair(source_server, target_server)
        except ValueError:
            return False
        return bool(self.get_server_client(source).is_configured() and self.get_server_client(target).is_configured())

    async def get_status(self, demo: bool = False, server: Optional[str] = None) -> dict[str, Any]:
        """Return real-time operational status and diagnostics."""
        recon = self.settings.get_reconciliation_settings(mask_token=True)
        active_srv = (server or recon.get("server_type", "plex") or "plex").lower().strip()

        if demo:
            return {
                "configured": True,
                "server_type": active_srv,
                "active_server": active_srv,
                "active_server_configured": True,
                "active_server_connected": True,
                "plex_configured": True,
                "plex_connected": True,
                "jellyfin_configured": True,
                "jellyfin_connected": True,
                "emby_configured": True,
                "emby_connected": True,
                "servers": {
                    "plex": {"configured": True, "connected": True},
                    "jellyfin": {"configured": True, "connected": True},
                    "emby": {"configured": True, "connected": True},
                },
                "trakt_authenticated": True,
                "simkl_authenticated": True,
                "server_to_server_ready": True,
                "is_scanning": False,
                "is_syncing": False,
                "last_scan_time": self._last_scan_time or (self._clock() - 3600),
                "last_sync_time": self._last_sync_time or (self._clock() - 1800),
                "diff_count": len(self.demo_mgr.get_demo_reconciliation()),
                "simkl_diff_count": len(self.demo_mgr.get_demo_simkl_reconciliation(active_srv)),
                "sync_progress": self._sync_progress,
                "interval_minutes": recon.get("interval_minutes", 60),
                "sync_on_startup": recon.get("sync_on_startup", False),
                "sync_ratings": recon.get("sync_ratings", True),
                "direction_default": recon.get("direction_default", "all"),
            }

        connections = {}
        for name, client in (("plex", self.plex), ("jellyfin", self.jellyfin), ("emby", self.emby)):
            connections[name] = (
                client.is_configured() and (await client.check_connection()).get("status") == "connected"
            )
        return self._status_summary(recon, active_srv, connections)

    def get_public_status(self, server: str | None = None) -> dict[str, Any]:
        """Report configured services without probing media servers."""
        recon = self.settings.get_reconciliation_settings(mask_token=True)
        active_server = (server or recon.get("server_type") or "plex").strip().lower()
        return self._status_summary(recon, active_server, None)

    def _status_summary(
        self, recon: dict[str, Any], active_server: str, connections: dict[str, bool] | None
    ) -> dict[str, Any]:
        configured = {
            "plex": self.plex.is_configured(),
            "jellyfin": self.jellyfin.is_configured(),
            "emby": self.emby.is_configured(),
        }
        active_server = active_server if active_server in configured else "plex"
        connected = {name: None if connections is None else connections[name] for name in configured}
        trakt_auth = self.get_trakt().is_authenticated()
        simkl_auth = bool(self.simkl and self.simkl.is_authenticated())
        summary = {
            "configured": any(configured.values()) and (trakt_auth or simkl_auth),
            "server_type": active_server,
            "active_server": active_server,
            "active_server_configured": configured[active_server],
            "active_server_connected": connected[active_server],
            "status_checked": connections is not None,
            **{f"{name}_configured": value for name, value in configured.items()},
            **{f"{name}_connected": value for name, value in connected.items()},
            "servers": {
                name: {"configured": value, "connected": connected[name]} for name, value in configured.items()
            },
            "trakt_authenticated": trakt_auth,
            "simkl_authenticated": simkl_auth,
            "server_to_server_ready": sum(1 for v in configured.values() if v) >= 2,
            "is_scanning": self._is_scanning,
            "is_syncing": self._is_syncing,
            "last_scan_time": self._last_scan_time,
            "last_sync_time": self._last_sync_time,
            "diff_count": len(self._last_diff),
            "simkl_diff_count": len(self._last_simkl_diff),
            "interval_minutes": recon.get("interval_minutes", self.config.REVERSE_SYNC_INTERVAL),
            "sync_on_startup": recon.get("sync_on_startup", self.config.REVERSE_SYNC_ON_STARTUP),
            "sync_ratings": recon.get("sync_ratings", self.config.REVERSE_SYNC_RATINGS),
            "direction_default": recon.get("direction_default", "all"),
            "scan_warnings": list(self._last_scan_warnings),
        }
        if connections is not None:
            summary["sync_progress"] = self._sync_progress
        return summary

    def _sync_ratings_enabled(self) -> bool:
        recon = self.settings.get_reconciliation_settings(mask_token=False)
        return bool(recon.get("sync_ratings", self.config.REVERSE_SYNC_RATINGS))

    async def _read_server_library(self, client: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Read all movie and episode rows from a media server library."""
        server_name = str(getattr(client, "server_type", "plex") or "plex")
        movies: list[dict[str, Any]] = []
        episodes: list[dict[str, Any]] = []
        for section in await client.get_library_sections():
            section_type = section.get("type")
            if section_type == "movie":
                rows = await client.get_movies(section["key"])
                for row in rows:
                    item = {**row, "library_section_title": row.get("library_section_title") or section.get("title")}
                    if self.match_override_mgr is not None:
                        item = self.match_override_mgr.apply_to_library_row("movie", server_name, item)
                    movies.append(item)
            elif section_type == "show":
                rows = await client.get_episodes(section["key"])
                for row in rows:
                    item = {**row, "library_section_title": row.get("library_section_title") or section.get("title")}
                    if self.match_override_mgr is not None:
                        item = self.match_override_mgr.apply_to_library_row("episode", server_name, item)
                    episodes.append(item)
        return movies, episodes

    async def scan_discrepancies(
        self,
        force: bool = False,
        demo: bool = False,
        server: Optional[str] = None,
        *,
        mode: ReconcileMode = "server_to_trakt",
        source_server: Optional[str] = None,
        target_server: Optional[str] = None,
        require_fresh: bool = False,
        warnings_out: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Scan media server and Trakt/Simkl—or two distinct media servers—to identify discrepancies."""
        scan_warnings: list[str] = []

        def _publish_warnings() -> None:
            self._last_scan_warnings = list(scan_warnings)
            if warnings_out is not None:
                warnings_out.extend(scan_warnings)

        if mode == "server_to_server":
            source, target = normalize_server_pair(source_server, target_server)
            if demo:
                return self.demo_mgr.get_demo_server_to_server_reconciliation(source, target)

            if self._is_syncing:
                raise RuntimeError("Reconciliation is already in progress.")

            self._last_scan_warnings = []
            source_client = self.get_server_client(source)
            target_client = self.get_server_client(target)
            missing = [
                srv for srv, cli in ((source, source_client), (target, target_client)) if not cli.is_configured()
            ]
            if missing:
                for srv in missing:
                    scan_warnings.append(f"{srv}_unconfigured")
                    logger.warning("Direct server reconciliation aborted: %s API not configured.", srv.capitalize())
                _publish_warnings()
                self._last_s2s_diff = []
                self._scan_generation += 1
                if require_fresh:
                    raise RuntimeError(
                        f"Both {source.capitalize()} and {target.capitalize()} "
                        "must be configured for direct reconciliation."
                    )
                return []

            async with self._lock:
                if self._is_syncing:
                    raise RuntimeError("Reconciliation is already in progress.")
                self._is_scanning = True
                self._scan_generation += 1
                generation = self._scan_generation
                self._last_s2s_diff = []
                try:
                    logger.info(
                        "Starting direct library reconciliation scan between %s and %s...",
                        source.capitalize(),
                        target.capitalize(),
                    )
                    src_movies, src_episodes = await self._read_server_library(source_client)
                    tgt_movies, tgt_episodes = await self._read_server_library(target_client)
                    diff = compare_media_servers(
                        source,
                        target,
                        src_movies,
                        tgt_movies,
                        src_episodes,
                        tgt_episodes,
                        ratings=self._sync_ratings_enabled(),
                    )
                    if generation != self._scan_generation:
                        raise RuntimeError("Server settings changed during reconciliation. Scan again.")
                    _publish_warnings()
                    self._last_s2s_diff = diff
                    self._last_scan_time = self._clock()
                    logger.info(
                        "Direct %s ↔ %s reconciliation scan complete: discovered %d discrepancies.",
                        source.capitalize(),
                        target.capitalize(),
                        len(diff),
                    )
                    return diff
                except Exception as exc:
                    self._last_s2s_diff = []
                    scan_warnings.append(f"scan_failed:{type(exc).__name__}")
                    _publish_warnings()
                    logger.error(
                        "Direct server reconciliation snapshot failed; cached actions were invalidated: %s", exc
                    )
                    if require_fresh:
                        raise
                    return []
                finally:
                    self._is_scanning = False

        if mode == "server_to_simkl":
            client = self.get_server_client(server)
            server_name = getattr(client, "server_type", "plex") if hasattr(client, "server_type") else "plex"
            if demo:
                return self.demo_mgr.get_demo_simkl_reconciliation(server_name)
            if self._is_syncing:
                raise RuntimeError("Reconciliation is already in progress.")
            self._last_scan_warnings = []
            if not client.is_configured():
                scan_warnings.append(f"{server_name}_unconfigured")
                _publish_warnings()
                self._last_simkl_diff = []
                self._scan_generation += 1
                if require_fresh:
                    raise RuntimeError(f"{server_name.capitalize()} is not configured for reconciliation.")
                return []
            if not (self.simkl and self.simkl.is_authenticated()):
                scan_warnings.append("simkl_unauthenticated")
                _publish_warnings()
                self._last_simkl_diff = []
                self._scan_generation += 1
                if require_fresh:
                    raise RuntimeError("Simkl authentication is required for reconciliation.")
                return []
            async with self._lock:
                if self._is_syncing:
                    raise RuntimeError("Reconciliation is already in progress.")
                self._is_scanning = True
                self._scan_generation += 1
                generation = self._scan_generation
                self._last_simkl_diff = []
                try:
                    logger.info(
                        "Starting library reconciliation scan between %s and Simkl...", server_name.capitalize()
                    )
                    simkl_library = SimklLibrary()
                    simkl_movies = extract_simkl_items(await self.simkl.get_all_items("movies"), "movies")
                    simkl_shows = extract_simkl_items(await self.simkl.get_all_items("shows"), "shows")
                    simkl_anime = extract_simkl_items(await self.simkl.get_all_items("anime"), "anime")
                    simkl_library.add_history(simkl_movies, simkl_shows + simkl_anime)
                    simkl_diff: list[dict[str, Any]] = []
                    for section in await client.get_library_sections():
                        if section["type"] == "movie":
                            kind, rows = "movie", await client.get_movies(section["key"])
                        elif section["type"] == "show":
                            kind, rows = "episode", await client.get_episodes(section["key"])
                        else:
                            continue
                        source_rows = []
                        for row in rows:
                            row_item = {
                                **row,
                                "library_section_title": row.get("library_section_title") or section.get("title"),
                            }
                            if self.match_override_mgr is not None:
                                row_item = self.match_override_mgr.apply_to_library_row(kind, server_name, row_item)
                            source_rows.append(row_item)
                        simkl_diff.extend(
                            simkl_library.compare(
                                server_name,
                                kind,
                                source_rows,
                                ratings=self._sync_ratings_enabled() and not scan_warnings,
                            )
                        )
                    if generation != self._scan_generation:
                        raise RuntimeError("Server settings changed during reconciliation. Scan again.")
                    _publish_warnings()
                    self._last_simkl_diff = simkl_diff
                    self._last_scan_time = self._clock()
                    logger.info("Simkl reconciliation scan complete: discovered %d discrepancies.", len(simkl_diff))
                    return simkl_diff
                except Exception as exc:
                    self._last_simkl_diff = []
                    scan_warnings.append(f"scan_failed:{type(exc).__name__}")
                    _publish_warnings()
                    logger.error("Simkl reverse sync snapshot failed; cached actions were invalidated: %s", exc)
                    if require_fresh:
                        raise
                    return []
                finally:
                    self._is_scanning = False

        if demo:
            return self.demo_mgr.get_demo_reconciliation()

        if self._is_syncing:
            raise RuntimeError("Reconciliation is already in progress.")

        self._last_scan_warnings = []

        client = self.get_server_client(server)
        server_name = getattr(client, "server_type", "plex") if hasattr(client, "server_type") else "plex"

        if not client.is_configured():
            logger.warning("Reverse sync scan aborted: %s API not configured.", server_name.capitalize())
            self._last_diff = []
            self._scan_generation += 1
            if require_fresh:
                raise RuntimeError(f"{server_name.capitalize()} is not configured for reconciliation.")
            return []

        trakt_client = self.get_trakt()
        if not trakt_client.is_authenticated():
            logger.warning("Reverse sync scan aborted: Trakt not authenticated.")
            self._last_diff = []
            self._scan_generation += 1
            if require_fresh:
                raise RuntimeError("Trakt authentication is required for reconciliation.")
            return []

        async with self._lock:
            if self._is_syncing:
                raise RuntimeError("Reconciliation is already in progress.")
            self._is_scanning = True
            self._scan_generation += 1
            generation = self._scan_generation
            self._last_diff = []
            try:
                logger.info("Starting library reconciliation scan between %s and Trakt...", server_name.capitalize())
                diff = []

                library = await self._load_trakt_library(trakt_client, warnings_out=scan_warnings)
                for section in await client.get_library_sections():
                    if section["type"] == "movie":
                        kind, rows = "movie", await client.get_movies(section["key"])
                    elif section["type"] == "show":
                        kind, rows = "episode", await client.get_episodes(section["key"])
                    else:
                        continue
                    source_rows = []
                    for row in rows:
                        row_item = {
                            **row,
                            "library_section_title": row.get("library_section_title") or section.get("title"),
                        }
                        if self.match_override_mgr is not None:
                            row_item = self.match_override_mgr.apply_to_library_row(kind, server_name, row_item)
                        source_rows.append(row_item)
                    diff.extend(
                        library.compare(
                            server_name,
                            kind,
                            source_rows,
                            ratings=self._sync_ratings_enabled() and not scan_warnings,
                        )
                    )

                if generation != self._scan_generation:
                    raise RuntimeError("Server settings changed during reconciliation. Scan again.")
                _publish_warnings()
                self._last_diff = diff
                self._last_scan_time = self._clock()
                logger.info("Library reconciliation scan complete: discovered %d discrepancies.", len(diff))
                return diff
            except Exception as exc:
                self._last_diff = []
                _publish_warnings()
                logger.error("Reverse sync snapshot failed; cached actions were invalidated: %s", exc)
                if require_fresh:
                    raise
                return []
            finally:
                self._is_scanning = False

    async def _load_trakt_library(self, client: TraktClient, *, warnings_out: list[str] | None = None) -> TraktLibrary:
        library = TraktLibrary()
        library.add_history(await client.get_watched_movies(), await client.get_watched_shows())
        if self._sync_ratings_enabled():
            ratings_reader = getattr(client, "get_ratings_for_reconciliation", None)
            legacy_reader_overridden = "get_ratings" in getattr(client, "__dict__", {})
            target_warnings = warnings_out if warnings_out is not None else self._last_scan_warnings
            for media_type, add_ratings in (
                ("movies", library.add_movie_ratings),
                ("episodes", library.add_episode_ratings),
            ):
                if inspect.iscoroutinefunction(ratings_reader) and not legacy_reader_overridden:
                    snapshot = await ratings_reader(media_type)
                    if (
                        isinstance(snapshot, tuple)
                        and len(snapshot) == 2
                        and isinstance(snapshot[0], list)
                        and isinstance(snapshot[1], int)
                    ):
                        rows, rejected = snapshot
                    else:
                        rows = await client.get_ratings(media_type)
                        rejected = 0
                    if rejected:
                        target_warnings.append(f"trakt_{media_type}_ratings_unusable_rows:{rejected}")
                else:
                    rows = await client.get_ratings(media_type)
                add_ratings(rows)
        return library

    def reconciliation_eligibility(
        self, item: dict[str, Any], server: str | None = None, *, automatic: bool = False
    ) -> EligibilityDecision:
        """Apply the same current destination and media checks to preview and execution."""
        action = item.get("action_recommended", "")
        if item.get("mode") == "server_to_server":
            origin_server = str(item.get("origin_server") or item.get("source_server") or "plex").strip().lower()
            dest_server = (
                str(item.get("destination_server") or item.get("server") or item.get("target_server") or "jellyfin")
                .strip()
                .lower()
            )
            media = self._reconciliation_media(item, origin_server)
            viewing = action.startswith("mark_") and action.endswith("_watched")
            if viewing:
                decision = self.eligibility.saved_viewing(
                    media, occurred_at=item.get("watched_at") or item.get("last_watched_at") or item.get("viewed_at")
                )
                if not decision.eligible:
                    return decision
            if not self.settings.is_server_enabled(dest_server):
                return EligibilityDecision(
                    False, f"{dest_server.capitalize()} is disabled in server settings.", "server_disabled"
                )
            if viewing:
                if automatic and self._active_viewing is not None:
                    dest_media = media.model_copy(
                        update={"server_type": dest_server, "rating_key": identifier(item.get("rating_key"))}
                    )
                    for active_srv, active_media in ((origin_server, media), (dest_server, dest_media)):
                        instance = self.plex.playback_server_id if active_srv == "plex" else None
                        if self._active_viewing(active_media, instance):
                            return EligibilityDecision(
                                False,
                                "Watched update deferred while playback or delivery is active.",
                                "playback_active",
                            )
                return decision
            return self.eligibility.media(media)

        item_server = item.get("server") or server or "plex"
        media = self._reconciliation_media(item, item_server)
        viewing = action in {"sync_to_trakt", "sync_to_simkl"} or (
            action.startswith("mark_") and action.endswith("_watched")
        )
        if viewing:
            if action not in {"sync_to_trakt", "sync_to_simkl"}:
                # The library and path describe the destination copy, not the tracker viewing's source.
                media.library_section_title = None
                media.file_path = None
            decision = self.eligibility.saved_viewing(
                media, occurred_at=item.get("watched_at") or item.get("last_watched_at") or item.get("viewed_at")
            )
            if not decision.eligible:
                return decision
        if action in _TRAKT_ACTIONS:
            operation = "ratings" if action == "sync_rating_to_trakt" else "history"
            decision = self.eligibility.destination("trakt", operation, media.media_type)
            if not decision.eligible:
                return decision
        elif action in _SIMKL_ACTIONS:
            operation = "ratings" if action == "sync_rating_to_simkl" else "history"
            decision = self.eligibility.destination("simkl", operation, media.media_type)
            if not decision.eligible:
                return decision
        elif not self.settings.is_server_enabled(item_server):
            return EligibilityDecision(
                False, f"{item_server.capitalize()} is disabled in server settings.", "server_disabled"
            )
        if viewing:
            if automatic and self._active_viewing is not None:
                instance = self.plex.playback_server_id if item_server == "plex" else None
                if self._active_viewing(media, instance):
                    return EligibilityDecision(
                        False, "Watched update deferred while playback or delivery is active.", "playback_active"
                    )
            return decision
        return self.eligibility.media(media)

    def get_chunked_diff(self, cursor: int = 0, limit: int = 50) -> dict[str, Any]:
        """Return a cursor-paginated slice of cached discrepancies to preserve low memory overhead."""
        diff = self._last_diff or []
        total = len(diff)
        c = max(0, cursor)
        lim = max(1, limit)
        chunk = diff[c : c + lim]
        next_cursor = (c + lim) if (c + lim) < total else None
        return {
            "status": "ok",
            "diff": chunk,
            "count": len(chunk),
            "total": total,
            "cursor": next_cursor,
            "has_more": next_cursor is not None,
        }

    async def execute_reconciliation(
        self,
        item_ids: Optional[list[str]] = None,
        direction: str = "all",
        demo: bool = False,
        server: Optional[str] = None,
        preview_items: Optional[list[dict[str, Any]]] = None,
        *,
        mode: ReconcileMode = "server_to_trakt",
        source_server: Optional[str] = None,
        target_server: Optional[str] = None,
        trigger: Literal["manual", "startup", "periodic", "cloud"] = "manual",
    ) -> dict[str, Any]:
        """Execute reconciliation actions for selected or all discrepancies."""
        norm_source: Optional[str]
        norm_target: Optional[str]
        if mode == "server_to_server":
            norm_source, norm_target = normalize_server_pair(source_server, target_server)
        else:
            norm_source = source_server.strip().lower() if source_server else None
            norm_target = target_server.strip().lower() if target_server else None

        if demo:
            if mode == "server_to_simkl":
                srv_name = (server or "plex").strip().lower()
                demo_rows = self.demo_mgr.get_demo_simkl_reconciliation(srv_name)
                selected_demo = [
                    {"id": row["id"], "action": row["action_recommended"], "status": "success"}
                    for row in demo_rows
                    if reconciliation_direction_matches(row.get("action_recommended", ""), direction, item=row)
                    and (not item_ids or row["id"] in item_ids)
                ]
                return {
                    "status": "success",
                    "mode": "server_to_simkl",
                    "total": len(selected_demo),
                    "reconciled": len(selected_demo),
                    "failed": 0,
                    "items": selected_demo,
                }
            if mode == "server_to_server":
                demo_rows = self.demo_mgr.get_demo_server_to_server_reconciliation(
                    norm_source or "plex", norm_target or "jellyfin"
                )
                selected_demo = [
                    {
                        "id": row["id"],
                        "action": row["action_recommended"],
                        "status": "success",
                        "origin_server": row["origin_server"],
                        "destination_server": row["destination_server"],
                    }
                    for row in demo_rows
                    if reconciliation_direction_matches(row.get("action_recommended", ""), direction, item=row)
                    and (not item_ids or row["id"] in item_ids)
                ]
                return {
                    "status": "success",
                    "mode": "server_to_server",
                    "source_server": norm_source,
                    "target_server": norm_target,
                    "total": len(selected_demo),
                    "reconciled": len(selected_demo),
                    "failed": 0,
                    "items": selected_demo,
                }
            return {
                "status": "success",
                "total": 4,
                "reconciled": 4,
                "failed": 0,
                "items": [
                    {"id": "movie:101", "action": "mark_plex_watched", "status": "success"},
                    {"id": "movie:102", "action": "sync_rating_to_plex", "status": "success"},
                    {"id": "episode:201", "action": "sync_to_trakt", "status": "success"},
                    {"id": "episode:202", "action": "mark_plex_watched", "status": "success"},
                ],
            }

        if self._is_syncing or self._is_scanning:
            return {"status": "in_progress", "message": "Reconciliation already in progress"}

        source_cache = (
            self._last_s2s_diff
            if mode == "server_to_server"
            else self._last_simkl_diff
            if mode == "server_to_simkl"
            else self._last_diff
        )
        target_items = []
        if preview_items is not None:
            target_items = list(preview_items)
        elif item_ids:
            target_set = set(item_ids)
            target_items = [item for item in source_cache if item["id"] in target_set]
        else:
            target_items = list(source_cache)

        discovered = len(target_items)
        if mode == "server_to_server":
            target_items = [
                item
                for item in target_items
                if item.get("mode") == "server_to_server"
                and item.get("source_server") == norm_source
                and item.get("target_server") == norm_target
                and reconciliation_direction_matches(item.get("action_recommended", ""), direction, item=item)
            ]
        elif mode == "server_to_simkl":
            target_items = [
                item
                for item in target_items
                if item.get("mode") == "server_to_simkl"
                and reconciliation_direction_matches(item.get("action_recommended", ""), direction, item=item)
                and (not server or not item.get("server") or item["server"] == server.strip().lower())
            ]
        else:
            target_items = [
                item
                for item in target_items
                if item.get("mode", "server_to_trakt") == "server_to_trakt"
                and reconciliation_direction_matches(item.get("action_recommended", ""), direction, item=item)
                and (not server or not item.get("server") or item["server"] == server.strip().lower())
            ]

        started_at = self._clock()
        self._is_syncing = True
        self._sync_progress = {
            "total": len(target_items),
            "current": 0,
            "success": 0,
            "failed": 0,
            "skipped": 0,
            "discovered": discovered,
            "remaining": discovered,
            "elapsed_seconds": 0.0,
            "in_progress": True,
            "status": "syncing",
            "message": f"Reconciling {len(target_items)} items...",
        }
        self._notify_progress()

        reconciled_items: dict[tuple[str, str, str], dict[str, Any]] = {}
        uncertain_history: set[tuple[str, str, str]] = set()
        item_results: list[dict[str, Any]] = []
        status = "failed"
        automatic = trigger != "manual"
        generation = self._scan_generation

        def item_key(item: dict[str, Any]) -> tuple[str, str, str]:
            dest = item.get("destination_server") or item.get("server") or server or "plex"
            return (str(item.get("mode") or "server_to_trakt"), str(dest), str(item.get("id") or ""))

        try:
            needs_trakt = any(item.get("action_recommended") in _TRAKT_ACTIONS for item in target_items)
            trakt_client = self.get_trakt() if needs_trakt else None
            for item in target_items:
                self._sync_progress["current"] += 1
                action = item.get("action_recommended", "")
                rating_key = item.get("rating_key", "")
                item_server = item.get("destination_server") or item.get("server") or server or "plex"
                client = self.get_server_client(item_server)
                success = False

                def check() -> EligibilityDecision:
                    if generation != self._scan_generation:
                        return EligibilityDecision(False, "Server settings changed. Scan again.", "stale")
                    return self.reconciliation_eligibility(item, server, automatic=automatic)

                decision = check()
                if not decision.eligible:
                    self._sync_progress["skipped"] += 1
                    item_results.append(
                        {
                            "id": item.get("id"),
                            "action": action,
                            "status": "skipped",
                            "reason": decision.reason,
                        }
                    )
                    continue

                def ignore_echo() -> None:
                    for key, _ in echo_keys(item_server, rating_key, item.get("ids")):
                        self.loop_prevention.ignore(key, ttl=180.0)

                def check_echo_send() -> EligibilityDecision:
                    current = check()
                    if current.eligible:
                        ignore_echo()
                    return current

                try:
                    tracker_result = None
                    if action.startswith("mark_") and action.endswith("_watched"):
                        success = await send_with_eligibility(check_echo_send, client.mark_as_watched(rating_key))
                    elif action.startswith("sync_rating_to_") and action not in _TRACKER_ACTIONS:
                        val = (
                            item.get("rating_to_apply")
                            if item.get("mode") == "server_to_server"
                            else item.get("simkl_rating")
                            if item.get("mode") == "server_to_simkl"
                            else item.get("trakt_rating")
                        )
                        if val is not None:
                            success = await send_with_eligibility(
                                check_echo_send, client.set_user_rating(rating_key, float(val))
                            )
                        else:
                            success = False
                    elif action == "sync_to_simkl" and self.simkl is not None:
                        tracker_result = await send_with_eligibility(
                            check,
                            self.simkl.bulk_sync_history(simkl_history_payload(item)),
                        )
                    elif action == "sync_rating_to_simkl" and self.simkl is not None:
                        rating = item.get("server_rating") or item.get("plex_rating")
                        if rating is not None:
                            tracker_result = await send_with_eligibility(
                                check,
                                self.simkl.bulk_sync_ratings(simkl_rating_payload(item, rating)),
                            )
                    elif action == "sync_to_trakt" and trakt_client is not None:
                        tracker_result = trakt_history_result(
                            await send_with_eligibility(
                                check,
                                trakt_client.sync_history(trakt_history_payload(item)),
                            )
                        )
                    elif action == "sync_rating_to_trakt" and trakt_client is not None:
                        rating = item.get("server_rating") or item.get("plex_rating")
                        if rating is not None:
                            tracker_result = trakt_rating_result(
                                await send_with_eligibility(
                                    check,
                                    trakt_client.sync_ratings(trakt_rating_payload(item, rating)),
                                )
                            )
                    if tracker_result is not None:
                        outcome = normalize_result(tracker_result)
                        if action in {"sync_to_trakt", "sync_to_simkl"} and (
                            delivery_outcome(tracker_result, duplicate_sensitive=True).retry
                            == RetryDisposition.CONFIRM_HISTORY
                        ):
                            uncertain_history.add(item_key(item))
                        hold_reason = tracker_result.get("retry_blocked") or tracker_result.get("reason")
                        if outcome.state == "skipped" or tracker_result.get("retry_blocked"):
                            self._sync_progress["skipped"] += 1
                            item_results.append(
                                {
                                    "id": item["id"],
                                    "action": action,
                                    "status": "skipped",
                                    "reason": str(hold_reason or "Tracker skipped this operation."),
                                }
                            )
                            continue
                        success = outcome.state == "success"

                except MediaSendHeld as exc:
                    self._sync_progress["skipped"] += 1
                    item_results.append(
                        {"id": item.get("id"), "action": action, "status": "skipped", "reason": str(exc)}
                    )
                    continue
                except asyncio.CancelledError:
                    if action in {"sync_to_trakt", "sync_to_simkl"}:
                        uncertain_history.add(item_key(item))
                    raise
                except Exception as exc:
                    if action in {"sync_to_trakt", "sync_to_simkl"}:
                        uncertain_history.add(item_key(item))
                    logger.warning("Reconciliation item failed (%s).", type(exc).__name__)
                    success = False

                if success:
                    self._sync_progress["success"] += 1
                    reconciled_items[item_key(item)] = item
                    result_item = {"id": item["id"], "action": action, "status": "success"}
                    if action in {"sync_to_trakt", "sync_to_simkl"}:
                        result_item.update(
                            source_server=item_server,
                            media_type=item.get("type"),
                            title=item.get("title"),
                            year=item.get("year"),
                            ids=dict(item.get("ids") or {}),
                            source_watched_at=item.get("watched_at"),
                        )
                    item_results.append(result_item)
                else:
                    self._sync_progress["failed"] += 1
                    failed_item = {"id": item["id"], "action": action, "status": "failed"}
                    if item_key(item) in uncertain_history:
                        tracker_label = "Simkl" if action == "sync_to_simkl" else "Trakt"
                        failed_item["reason"] = (
                            f"{tracker_label} history write was unconfirmed. Scan again before retrying."
                        )
                    elif action == "sync_rating_to_trakt" and tracker_result is not None:
                        if tracker_result.get("error") == "Trakt did not match the rated item.":
                            failed_item["reason"] = "Trakt did not match the rated item."
                    item_results.append(failed_item)
                self._notify_progress()

            status = "completed"
        except asyncio.CancelledError:
            status = "cancelled"
            raise
        finally:
            if uncertain_history:
                self._scan_generation += 1
            if mode == "server_to_server":
                self._last_s2s_diff = [
                    item
                    for item in self._last_s2s_diff
                    if reconciled_items.get(item_key(item)) != item and item_key(item) not in uncertain_history
                ]
            elif mode == "server_to_simkl":
                self._last_simkl_diff = [
                    item
                    for item in self._last_simkl_diff
                    if reconciled_items.get(item_key(item)) != item and item_key(item) not in uncertain_history
                ]
            else:
                self._last_diff = [
                    item
                    for item in self._last_diff
                    if reconciled_items.get(item_key(item)) != item and item_key(item) not in uncertain_history
                ]
            finished_at = self._clock()
            progress = self._sync_progress
            progress.update(
                in_progress=False,
                status=status,
                remaining=discovered - progress["success"],
                elapsed_seconds=round(max(0.0, finished_at - started_at), 3),
                message=(
                    f"Reconciliation {status}. {progress['success']} succeeded, "
                    f"{progress['skipped']} skipped, {progress['failed']} failed."
                ),
            )
            if status == "completed":
                self._last_sync_time = finished_at
            self._notify_progress()
            direction_label = (
                "source_to_target"
                if direction == "source_to_target"
                else "target_to_source"
                if direction == "target_to_source"
                else "trakt_to_server"
                if direction in {"trakt_to_server", "trakt_to_plex"}
                else "server_to_trakt"
                if direction in {"server_to_trakt", "plex_to_trakt"}
                else "all"
            )
            logger.info(
                "Server reconciliation %s: trigger=%s direction=%s discovered=%d selected=%d "
                "reconciled=%d skipped=%d failed=%d remaining=%d elapsed_seconds=%.3f mode=%s",
                status,
                trigger,
                direction_label,
                progress["discovered"],
                progress["total"],
                progress["success"],
                progress["skipped"],
                progress["failed"],
                progress["remaining"],
                progress["elapsed_seconds"],
                mode,
            )
            self._is_syncing = False

        return {
            "status": "success",
            "total": self._sync_progress["total"],
            "discovered": discovered,
            "reconciled": self._sync_progress["success"],
            "failed": self._sync_progress["failed"],
            "skipped": self._sync_progress["skipped"],
            "remaining": self._sync_progress["remaining"],
            "elapsed_seconds": self._sync_progress["elapsed_seconds"],
            "items": item_results,
        }

    async def mirror_watched_status(
        self,
        media: Any,
        source_server: Optional[str] = None,
    ) -> dict[str, Any]:
        """Mirrors a watched item from source_server to all other active/configured media servers in real-time."""
        if not self.settings.is_multi_server_mirroring_enabled():
            return {"status": "skipped", "reason": "multi_server_mirroring_disabled"}

        src = (source_server or "").strip().lower()
        results: dict[str, Any] = {"source": src, "mirrored": [], "failed": [], "skipped": []}

        # Determine target servers: configured and enabled, excluding source
        potential_targets: list[tuple[str, Any]] = []
        if src != "plex" and self.plex.is_configured() and self.settings.is_server_enabled("plex"):
            potential_targets.append(("plex", self.plex))
        if src != "jellyfin" and self.jellyfin.is_configured() and self.settings.is_server_enabled("jellyfin"):
            potential_targets.append(("jellyfin", self.jellyfin))
        if src != "emby" and self.emby.is_configured() and self.settings.is_server_enabled("emby"):
            potential_targets.append(("emby", self.emby))

        if not potential_targets:
            return {"status": "noop", "reason": "no_other_active_servers", "results": results}

        for srv_name, client in potential_targets:
            try:
                initial_eligibility = self.eligibility.live_viewing(media)
                if not initial_eligibility.eligible:
                    results["skipped"].append({"server": srv_name, "reason": initial_eligibility.reason})
                    continue
                item = await client.find_item(media)
                if not item or not item.get("rating_key"):
                    logger.debug(f"Mirroring: Item '{getattr(media, 'title', '')}' not found on {srv_name}")
                    results["skipped"].append({"server": srv_name, "reason": "not_found"})
                    continue

                rating_key = str(item["rating_key"])
                if not self.settings.is_server_enabled(srv_name):
                    results["skipped"].append({"server": srv_name, "reason": "server_disabled"})
                    continue
                media_eligibility = self.eligibility.live_viewing(media)
                if not media_eligibility.eligible:
                    results["skipped"].append({"server": srv_name, "reason": media_eligibility.reason})
                    continue
                # Suppress bounce-back webhook loop for this item on the target server
                for key, _ in echo_keys(srv_name, rating_key, item.get("ids") or media.ids):
                    self.loop_prevention.ignore(key, ttl=180.0)

                def mirror_decision() -> EligibilityDecision:
                    if not self.settings.is_server_enabled(srv_name):
                        return EligibilityDecision(False, "Destination server disabled.", "server_disabled")
                    return self.eligibility.live_viewing(media)

                success = await send_with_eligibility(mirror_decision, client.mark_as_watched(rating_key))
                if success:
                    logger.info(
                        f"Multi-Server Mirroring: Marked '{getattr(media, 'title', '')}' "
                        f"as watched on {srv_name} (key: {rating_key})"
                    )
                    results["mirrored"].append({"server": srv_name, "rating_key": rating_key})
                else:
                    logger.warning(
                        f"Multi-Server Mirroring: Failed to mark '{getattr(media, 'title', '')}' "
                        f"as watched on {srv_name}"
                    )
                    results["failed"].append({"server": srv_name, "rating_key": rating_key, "error": "api_call_failed"})
            except MediaSendHeld as exc:
                results["skipped"].append({"server": srv_name, "reason": str(exc)})
            except Exception as e:
                logger.error(f"Error mirroring '{getattr(media, 'title', '')}' to {srv_name}: {e}")
                results["failed"].append({"server": srv_name, "error": str(e)})

        return {"status": "completed", "results": results}

    async def mirror_rating(
        self,
        media: Any,
        rating_10: float,
        source_server: Optional[str] = None,
    ) -> dict[str, Any]:
        """Mirrors a user rating from source_server to all other active/configured media servers in real-time."""
        if not self.settings.is_multi_server_mirroring_enabled():
            return {"status": "skipped", "reason": "multi_server_mirroring_disabled"}

        src = (source_server or "").strip().lower()
        results: dict[str, Any] = {"source": src, "mirrored": [], "failed": [], "skipped": []}

        potential_targets: list[tuple[str, Any]] = []
        if src != "plex" and self.plex.is_configured() and self.settings.is_server_enabled("plex"):
            potential_targets.append(("plex", self.plex))
        if src != "jellyfin" and self.jellyfin.is_configured() and self.settings.is_server_enabled("jellyfin"):
            potential_targets.append(("jellyfin", self.jellyfin))
        if src != "emby" and self.emby.is_configured() and self.settings.is_server_enabled("emby"):
            potential_targets.append(("emby", self.emby))

        if not potential_targets:
            return {"status": "noop", "reason": "no_other_active_servers", "results": results}

        for srv_name, client in potential_targets:
            try:
                item = await client.find_item(media)
                if not item or not item.get("rating_key"):
                    results["skipped"].append({"server": srv_name, "reason": "not_found"})
                    continue

                rating_key = str(item["rating_key"])
                if not self.settings.is_server_enabled(srv_name):
                    results["skipped"].append({"server": srv_name, "reason": "server_disabled"})
                    continue
                media_eligibility = self.eligibility.media(media)
                if not media_eligibility.eligible:
                    results["skipped"].append({"server": srv_name, "reason": media_eligibility.reason})
                    continue
                for key, _ in echo_keys(srv_name, rating_key, item.get("ids") or media.ids):
                    self.loop_prevention.ignore(key, ttl=180.0)

                success = await client.set_user_rating(rating_key, rating_10)
                if success:
                    logger.info(
                        f"Multi-Server Mirroring: Set rating {rating_10}/10 for "
                        f"'{getattr(media, 'title', '')}' on {srv_name} (key: {rating_key})"
                    )
                    results["mirrored"].append({"server": srv_name, "rating_key": rating_key})
                else:
                    results["failed"].append({"server": srv_name, "rating_key": rating_key, "error": "api_call_failed"})
            except Exception as e:
                logger.error(f"Error mirroring rating to {srv_name}: {e}")
                results["failed"].append({"server": srv_name, "error": str(e)})

        return {"status": "completed", "results": results}

    async def run_startup_sync(self) -> None:
        """Run scan and reconciliation on startup in the background if configured."""
        recon = self.settings.get_reconciliation_settings(mask_token=False)
        sync_startup = recon.get("sync_on_startup", self.config.REVERSE_SYNC_ON_STARTUP)
        if not sync_startup or not self.is_configured():
            return

        logger.info("Reverse Sync: Startup scan scheduled (sync_on_startup=true). Waiting 15s for server warmup...")
        await self._sleep(15.0)
        try:
            diff = await self.scan_discrepancies(require_fresh=True)
            await self.execute_reconciliation(direction="trakt_to_server", preview_items=diff, trigger="startup")
        except Exception as exc:
            logger.error("Error during startup reverse sync: %s", exc)

    async def register_webhook(self, server: str, webhook_url: Optional[str] = None) -> dict[str, Any]:
        """Automatically register the Omniscrobble webhook endpoint with the specified media server."""
        target = (server or "plex").lower().strip()
        client = self.get_server_client(target)
        if not client.is_configured():
            return {
                "success": False,
                "server": target,
                "error": f"{target.capitalize()} server URL or token is not configured.",
            }

        target_url = (webhook_url or "").strip()
        if not target_url:
            path_map = {
                "plex": "/webhook",
                "jellyfin": "/webhook/jellyfin",
                "emby": "/webhook/emby",
            }
            target_url = path_map.get(target, "/webhook")

        result: dict[str, Any] = await client.register_webhook(target_url)
        return result


@lru_cache(maxsize=1)
def _legacy_default() -> ReverseSyncManager:
    """Construct the compatibility default only when explicitly requested."""
    Config.ensure_environment()
    return ReverseSyncManager()


def __getattr__(name: str) -> Any:
    if name == "reverse_sync_mgr":
        return _legacy_default()
    raise AttributeError(name)
