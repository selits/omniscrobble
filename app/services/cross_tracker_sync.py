"""Cross-Tracker Watched History Importer and Two-Way Sync Engine.

Coordinates bi-directional library reconciliation and bulk synchronization
between Trakt.tv and Simkl.com across Movies, TV Shows, Anime, and Ratings.
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
from collections.abc import Callable
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

from app.clients.simkl_client import SimklClient
from app.clients.tmdb_client import TMDbClient
from app.clients.trakt_client import TraktClient
from app.clocks import Clock, Sleep, resolve_clock, resolve_sleep
from app.plex_parser import ParsedMedia
from app.services.atomic_writer import atomic_write_json
from app.services.demo_manager import DemoManager
from app.services.eligibility import EligibilityDecision, EligibilityPolicy, send_with_eligibility
from app.services.result_normalizer import normalize_result, trakt_history_result
from app.services.tracker_reconciliation import (
    build_simkl_history_payload,
    build_simkl_ratings_payload,
    build_trakt_history_payload,
    build_trakt_ratings_payload,
    compare_trakt_simkl,
    compare_trakt_tmdb,
    conflict_group,
    extract_simkl_items,
    resolve_rating_conflicts,
    trakt_rating,
)

if TYPE_CHECKING:
    from app.clients.anilist_client import AniListClient
    from app.clients.mal_client import MyAnimeListClient
    from app.services.anime_resolver import AnimeResolver
    from app.services.match_override_manager import MatchOverrideManager

logger = logging.getLogger("omniscrobble.cross_sync")

_BATCH_ORDER = (
    ("tmdb_to_trakt", "rating"),
    ("trakt_to_simkl", "watched"),
    ("trakt_to_simkl", "rating"),
    ("simkl_to_trakt", "watched"),
    ("simkl_to_trakt", "rating"),
)
_SIMKL_DIRECTIONS = {"trakt_to_simkl", "simkl_to_trakt"}
_TMDB_DIRECTIONS = {"trakt_to_tmdb", "tmdb_to_trakt"}
_ANIME_DIRECTIONS = {"trakt_to_anilist", "simkl_to_anilist", "trakt_to_mal", "simkl_to_mal"}
_ANIME_PACING_SECONDS = 0.75


class CrossTrackerSyncManager:
    """Reconciles Trakt, Simkl, TMDb, AniList, and MyAnimeList history and ratings."""

    def __init__(
        self,
        trakt_client: Optional[TraktClient] = None,
        simkl_client: Optional[SimklClient] = None,
        tmdb_client: Optional[TMDbClient] = None,
        provenance_file: Optional[Path] = None,
        *,
        anilist_client: Optional[AniListClient] = None,
        mal_client: Optional[MyAnimeListClient] = None,
        anime_resolver: Optional[AnimeResolver] = None,
        task_factory: Any = None,
        clock: Clock | None = None,
        sleep: Sleep | None = None,
        eligibility_policy: EligibilityPolicy | None = None,
        on_progress: Callable[[dict[str, Any]], Any] | None = None,
        match_override_mgr: MatchOverrideManager | None = None,
    ) -> None:
        self._sleep = resolve_sleep(sleep)
        self._clock = resolve_clock(clock)
        self.eligibility = eligibility_policy
        self.task_factory = task_factory or asyncio.create_task
        self._on_progress = on_progress
        self.match_override_mgr = match_override_mgr
        self.demo_mgr = DemoManager(clock=self._clock)
        self.trakt = trakt_client
        self.simkl = simkl_client
        self.tmdb = tmdb_client
        self.anilist = anilist_client
        self.mal = mal_client
        self.anime_resolver = anime_resolver
        self.provenance_file = Path(provenance_file) if provenance_file else None
        self._provenance: list[dict[str, Any]] = self._load_provenance()
        self._lock = asyncio.Lock()
        self._is_scanning: bool = False
        self._is_syncing: bool = False
        self._last_scan_time: Optional[float] = None
        self._last_sync_time: Optional[float] = None
        self._last_diff: list[dict[str, Any]] = []
        self.scan_id: str | None = None
        self._scan_connection: bytes | None = None
        self._sync_progress: dict[str, Any] = {
            "total": 0,
            "current": 0,
            "success": 0,
            "failed": 0,
            "skipped": 0,
            "in_progress": False,
            "status": "idle",
            "message": "",
        }

    def _notify_progress(self) -> None:
        if self._on_progress is None:
            return
        self._on_progress(
            {
                "mode": "cross_sync",
                "status": str(self._sync_progress.get("status") or "idle"),
                "in_progress": bool(self._sync_progress.get("in_progress")),
                "processed": int(self._sync_progress.get("current") or 0),
                "total": int(self._sync_progress.get("total") or 0),
            }
        )

    def _load_provenance(self) -> list[dict[str, Any]]:
        if not self.provenance_file or not self.provenance_file.exists():
            return []
        try:
            payload = json.loads(self.provenance_file.read_text(encoding="utf-8"))
            records = payload.get("records", []) if isinstance(payload, dict) else []
            return [record for record in records if isinstance(record, dict)][-500:]
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Could not load cross-sync provenance: %s", exc)
            return []

    def get_provenance(self, limit: int = 100, *, include_watched: bool = True) -> list[dict[str, Any]]:
        """Return recent credential-free records of applied history and rating syncs."""
        records = (
            self._provenance
            if include_watched
            else [record for record in self._provenance if record.get("sync_type") != "watched"]
        )
        return [dict(record) for record in records[-max(1, min(limit, 500)) :]][::-1]

    def _record_provenance(self, items: list[dict[str, Any]]) -> None:
        now = datetime.fromtimestamp(self._clock(), timezone.utc).isoformat()
        for item in items:
            sync_type = item.get("sync_type")
            direction = str(item.get("direction") or "")
            if sync_type == "watched" and direction in ({"simkl_to_trakt", "trakt_to_simkl"} | _ANIME_DIRECTIONS):
                self._provenance.append(
                    {
                        "item_id": item.get("id"),
                        "sync_type": "watched",
                        "media_type": item.get("media_type"),
                        "title": item.get("title"),
                        "year": item.get("year"),
                        "ids": dict(item.get("ids") or {}),
                        "direction": direction,
                        "source": direction.split("_to_", 1)[0],
                        "destination": direction.rsplit("_to_", 1)[-1],
                        "source_watched_at": item.get("watched_at"),
                        "applied_at": now,
                    }
                )
                continue
            if not item.get("rating_conflict_key"):
                continue
            self._provenance.append(
                {
                    "item_id": item.get("id"),
                    "sync_type": "rating",
                    "conflict_key": item.get("rating_conflict_key"),
                    "media_type": item.get("media_type"),
                    "title": item.get("title"),
                    "year": item.get("year"),
                    "direction": item.get("direction"),
                    "source": item.get("direction", "").split("_to_", 1)[0],
                    "policy": item.get("resolution_policy", "manual"),
                    "rating": item.get("source_rating"),
                    "applied_rating": (
                        trakt_rating(item["source_rating"])
                        if item.get("direction", "").endswith("_to_trakt")
                        else item.get("source_rating")
                    ),
                    "applied_at": now,
                }
            )
        self._provenance = self._provenance[-500:]
        if self.provenance_file:
            atomic_write_json(self.provenance_file, {"version": 1, "records": self._provenance})

    def _tmdb_ratings_ready(self) -> bool:
        return bool(self.tmdb and self.tmdb.is_authenticated())

    def _anilist_ready(self) -> bool:
        return bool(self.anilist and self.anilist.is_authenticated())

    def _mal_ready(self) -> bool:
        return bool(self.mal and self.mal.is_authenticated())

    def is_configured(self, demo: bool = False) -> bool:
        """Check if both Trakt and Simkl are authenticated and ready."""
        if demo:
            return True
        trakt_ready = self.trakt is not None and self.trakt.is_authenticated()
        simkl_ready = self.simkl is not None and self.simkl.is_authenticated()
        return trakt_ready and simkl_ready

    async def get_status(self, demo: bool = False) -> dict[str, Any]:
        """Return operational status and reconciliation metrics."""
        if demo:
            demo_diff = self.demo_mgr.get_demo_cross_tracker_diff()
            return {
                "configured": True,
                "trakt_authenticated": True,
                "simkl_authenticated": True,
                "tmdb_authenticated": True,
                "anilist_authenticated": True,
                "mal_authenticated": True,
                "is_scanning": False,
                "is_syncing": False,
                "last_scan_time": self._last_scan_time or (self._clock() - 1200),
                "last_sync_time": self._last_sync_time or (self._clock() - 3600),
                "diff_count": len(demo_diff),
                "diff_by_direction": {
                    "trakt_to_simkl": len([d for d in demo_diff if d.get("direction") == "trakt_to_simkl"]),
                    "simkl_to_trakt": len([d for d in demo_diff if d.get("direction") == "simkl_to_trakt"]),
                    "trakt_to_tmdb": len([d for d in demo_diff if d.get("direction") == "trakt_to_tmdb"]),
                    "tmdb_to_trakt": len([d for d in demo_diff if d.get("direction") == "tmdb_to_trakt"]),
                    "trakt_to_anilist": len([d for d in demo_diff if d.get("direction") == "trakt_to_anilist"]),
                    "simkl_to_anilist": len([d for d in demo_diff if d.get("direction") == "simkl_to_anilist"]),
                    "trakt_to_mal": len([d for d in demo_diff if d.get("direction") == "trakt_to_mal"]),
                    "simkl_to_mal": len([d for d in demo_diff if d.get("direction") == "simkl_to_mal"]),
                },
                "sync_progress": self._sync_progress,
            }

        trakt_auth = bool(self.trakt and self.trakt.is_authenticated())
        simkl_auth = bool(self.simkl and self.simkl.is_authenticated())
        tmdb_auth = self._tmdb_ratings_ready()
        anilist_auth = self._anilist_ready()
        mal_auth = self._mal_ready()
        diff_count = len(self._last_diff)

        t_to_s = len([d for d in self._last_diff if d.get("direction") == "trakt_to_simkl"])
        s_to_t = len([d for d in self._last_diff if d.get("direction") == "simkl_to_trakt"])
        anime_ready = anilist_auth or mal_auth

        return {
            "configured": (trakt_auth and (simkl_auth or tmdb_auth or anime_ready)) or (simkl_auth and anime_ready),
            "trakt_authenticated": trakt_auth,
            "simkl_authenticated": simkl_auth,
            "tmdb_authenticated": tmdb_auth,
            "anilist_authenticated": anilist_auth,
            "mal_authenticated": mal_auth,
            "is_scanning": self._is_scanning,
            "is_syncing": self._is_syncing,
            "last_scan_time": self._last_scan_time,
            "last_sync_time": self._last_sync_time,
            "diff_count": diff_count,
            "diff_by_direction": {
                "trakt_to_simkl": t_to_s,
                "simkl_to_trakt": s_to_t,
                "trakt_to_tmdb": len([d for d in self._last_diff if d.get("direction") == "trakt_to_tmdb"]),
                "tmdb_to_trakt": len([d for d in self._last_diff if d.get("direction") == "tmdb_to_trakt"]),
                "trakt_to_anilist": len([d for d in self._last_diff if d.get("direction") == "trakt_to_anilist"]),
                "simkl_to_anilist": len([d for d in self._last_diff if d.get("direction") == "simkl_to_anilist"]),
                "trakt_to_mal": len([d for d in self._last_diff if d.get("direction") == "trakt_to_mal"]),
                "simkl_to_mal": len([d for d in self._last_diff if d.get("direction") == "simkl_to_mal"]),
            },
            "sync_progress": self._sync_progress,
        }

    def _connection_stamp(self) -> bytes:
        """Compare scan and write credentials without retaining or exposing their values."""
        values = (
            id(self.trakt),
            getattr(self.trakt, "account_generation", None),
            getattr(self.trakt, "api_url", None),
            getattr(self.trakt, "effective_client_id", None),
            getattr(self.trakt, "access_token", None),
            id(self.simkl),
            getattr(self.simkl, "account_generation", None),
            getattr(self.simkl, "base_url", None),
            getattr(self.simkl, "effective_client_id", None),
            id(self.tmdb),
            getattr(self.tmdb, "account_generation", None),
            getattr(self.tmdb, "api_key", None),
            getattr(self.tmdb, "access_token", None),
            getattr(self.tmdb, "session_id", None),
            id(self.anilist),
            getattr(self.anilist, "access_token", None),
            id(self.mal),
            getattr(self.mal, "access_token", None),
        )
        return sha256(json.dumps([str(value) for value in values]).encode()).digest()

    def _clear_scan(self) -> None:
        self._last_diff = []
        self.scan_id = None
        self._scan_connection = None

    async def scan_discrepancies(
        self,
        force: bool = False,
        demo: bool = False,
        *,
        require_fresh: bool = False,
    ) -> list[dict[str, Any]]:
        """Scan both trackers, compare watched states & ratings, and compute discrepancies."""
        if demo:
            return self.demo_mgr.get_demo_cross_tracker_diff()

        trakt_ready = bool(self.trakt and self.trakt.is_authenticated())
        simkl_ready = bool(self.simkl and self.simkl.is_authenticated())
        anilist_ready = self._anilist_ready()
        mal_ready = self._mal_ready()
        anime_ready = anilist_ready or mal_ready
        if not trakt_ready and not (simkl_ready and anime_ready):
            logger.warning("Cross-tracker scan aborted: Trakt or Simkl+AniList/MAL must be authenticated.")
            self._clear_scan()
            if require_fresh:
                raise RuntimeError(
                    "Trakt, or Simkl with AniList/MAL, must be authenticated for cross-tracker reconciliation."
                )
            return []

        if self._is_scanning and not (force or require_fresh):
            logger.info("Cross-tracker scan already in progress; returning cached diff.")
            return self._last_diff

        async with self._lock:
            if self._is_syncing:
                raise RuntimeError("Cross-tracker synchronization is already in progress.")
            self._is_scanning = True
            self._clear_scan()
            failures: list[Exception] = []
            completed_scopes: list[list[dict[str, Any]]] = []
            try:
                connection = self._connection_stamp()
                if trakt_ready and simkl_ready:
                    try:
                        logger.info("Starting cross-tracker library reconciliation scan (Trakt <-> Simkl)...")
                        completed_scopes.append(await self._scan_trakt_simkl())
                    except Exception as e:
                        failures.append(e)
                        logger.error("Trakt–Simkl scan failed; cached actions were invalidated: %s", e)

                if trakt_ready and self._tmdb_ratings_ready():
                    try:
                        completed_scopes.append(await self._scan_trakt_tmdb_ratings())
                    except Exception as e:
                        failures.append(e)
                        logger.error("Trakt–TMDb scan failed; cached actions were invalidated: %s", e)

                if anime_ready and (trakt_ready or simkl_ready):
                    try:
                        completed_scopes.append(
                            await self._scan_anime_targets(
                                trakt_ready=trakt_ready,
                                simkl_ready=simkl_ready,
                                anilist_ready=anilist_ready,
                                mal_ready=mal_ready,
                            )
                        )
                    except Exception as e:
                        failures.append(e)
                        logger.error("Anime cross-sync scan failed; cached actions were invalidated: %s", e)

                if connection != self._connection_stamp():
                    raise RuntimeError("Tracker credentials changed during the scan. Scan again.")
                merged_diff = [item for scope in completed_scopes for item in scope]
                if self.match_override_mgr is not None:
                    merged_diff = [self.match_override_mgr.apply_to_cross_sync_item(item) for item in merged_diff]
                self._last_diff = merged_diff
                if completed_scopes:
                    self._scan_connection = connection
                    self.scan_id = secrets.token_urlsafe(24)
                    self._last_scan_time = self._clock()

                if not completed_scopes and not failures:
                    failures.append(RuntimeError("Cross-tracker scan needs Simkl or an authenticated TMDb account."))
                if failures and require_fresh:
                    raise RuntimeError(
                        "One or more reconciliation snapshots could not be read completely."
                    ) from failures[0]

                diff = self._last_diff
                if failures:
                    return diff
                logger.info(
                    "Cross-tracker reconciliation completed: %d total discrepancies "
                    "(%d Trakt->Simkl, %d Simkl->Trakt).",
                    len(diff),
                    len([d for d in diff if d["direction"] == "trakt_to_simkl"]),
                    len([d for d in diff if d["direction"] == "simkl_to_trakt"]),
                )
                return diff
            finally:
                self._is_scanning = False

    async def _scan_trakt_simkl(self) -> list[dict[str, Any]]:
        if self.trakt is None or self.simkl is None:
            return []
        trakt_movies = await self.trakt.get_watched_movies()
        trakt_shows = await self.trakt.get_watched_shows()
        trakt_ratings = await self.trakt.get_ratings("movies")
        simkl_movies = extract_simkl_items(await self.simkl.get_all_items("movies"), "movies")
        simkl_shows = extract_simkl_items(await self.simkl.get_all_items("shows"), "shows")
        simkl_anime = extract_simkl_items(await self.simkl.get_all_items("anime"), "anime")
        return compare_trakt_simkl(trakt_movies, trakt_shows, trakt_ratings, simkl_movies, simkl_shows + simkl_anime)

    async def _scan_trakt_tmdb_ratings(self) -> list[dict[str, Any]]:
        """Build two-way Trakt/TMDb rating actions using TMDb IDs only."""
        if not (self.trakt and self.tmdb and self._tmdb_ratings_ready()):
            return []
        trakt_ratings = await self.trakt.get_ratings("movies") + await self.trakt.get_ratings("shows")
        tmdb_movies = await self.tmdb.get_rated_items("movie")
        tmdb_shows = await self.tmdb.get_rated_items("tv")
        return compare_trakt_tmdb(trakt_ratings, tmdb_movies, tmdb_shows)

    @staticmethod
    def _highest_watched_episode(seasons: Any) -> tuple[int, int, str | None]:
        highest_ep = 0
        highest_season = 1
        latest_watched_at: str | None = None
        if not isinstance(seasons, list):
            return highest_season, highest_ep, latest_watched_at
        for season in seasons:
            if not isinstance(season, dict):
                continue
            s_num = int(season.get("number") or 1)
            for ep in season.get("episodes", []) or []:
                if not isinstance(ep, dict):
                    continue
                if not (ep.get("watched") or ep.get("completed") or ep.get("watched_at") or ep.get("plays")):
                    continue
                ep_num = int(ep.get("number") or 0)
                if ep_num >= highest_ep:
                    highest_ep = ep_num
                    highest_season = s_num
                ts = ep.get("last_watched_at") or ep.get("watched_at")
                if isinstance(ts, str) and (latest_watched_at is None or ts > latest_watched_at):
                    latest_watched_at = ts
        return highest_season, highest_ep, latest_watched_at

    async def _resolve_anime_ids(
        self, title: str, year: int | None, raw_ids: dict[str, Any]
    ) -> tuple[int | None, int | None]:
        def _as_int(value: Any) -> int | None:
            if value is None or isinstance(value, bool):
                return None
            try:
                parsed = int(str(value).strip())
            except ValueError:
                return None
            return parsed if parsed > 0 else None

        show_ids = {k: v for k, v in (raw_ids or {}).items() if v is not None}
        anilist_id = _as_int(show_ids.get("anilist"))
        mal_id = _as_int(show_ids.get("mal"))
        if anilist_id and mal_id:
            return anilist_id, mal_id
        media = ParsedMedia(
            event="cross_tracker_sync",
            username="",
            media_type="show",
            title=title,
            show_title=title,
            show_year=year,
            year=year,
            ids=show_ids,
            show_ids=show_ids,
            ids_scope="show",
        )
        if self.match_override_mgr is not None:
            media, _ = self.match_override_mgr.apply_to_media(media, record_hit=False)
            anilist_id = anilist_id or _as_int(media.show_ids.get("anilist") or media.ids.get("anilist"))
            mal_id = mal_id or _as_int(media.show_ids.get("mal") or media.ids.get("mal"))
        if (not anilist_id or not mal_id) and self.anime_resolver is not None:
            resolved = await self.anime_resolver.resolve(media)
            if isinstance(resolved, dict):
                anilist_id = anilist_id or _as_int(resolved.get("anilist_id"))
                mal_id = mal_id or _as_int(resolved.get("mal_id"))
        return anilist_id, mal_id

    async def _scan_anime_targets(
        self,
        *,
        trakt_ready: bool,
        simkl_ready: bool,
        anilist_ready: bool,
        mal_ready: bool,
    ) -> list[dict[str, Any]]:
        """Build anime progress/rating cross-sync actions from Trakt and Simkl into AniList/MAL."""
        items: list[dict[str, Any]] = []
        sources: list[tuple[str, list[dict[str, Any]]]] = []
        if trakt_ready and self.trakt is not None:
            trakt_shows = await self.trakt.get_watched_shows()
            sources.append(("trakt", trakt_shows if isinstance(trakt_shows, list) else []))
        if simkl_ready and self.simkl is not None:
            simkl_anime = extract_simkl_items(await self.simkl.get_all_items("anime"), "anime")
            sources.append(("simkl", simkl_anime))

        for source_name, rows in sources:
            for row in rows:
                show = row.get("show") or row.get("anime") or row
                if not isinstance(show, dict):
                    continue
                title = str(show.get("title") or "").strip()
                if not title:
                    continue
                year = show.get("year") if isinstance(show.get("year"), int) else None
                raw_ids = dict(show.get("ids") or {})
                # For Trakt, only process explicit anime so general TV shows are not sent to AniList/MAL.
                if source_name == "trakt":
                    has_anime_id = any(raw_ids.get(k) for k in ("anilist", "mal", "anidb"))
                    is_explicit = False
                    if not has_anime_id and self.anime_resolver is not None:
                        probe = ParsedMedia(
                            event="cross_tracker_sync",
                            username="",
                            media_type="show",
                            title=title,
                            show_title=title,
                            show_year=year,
                            year=year,
                            ids=raw_ids,
                            show_ids=raw_ids,
                            ids_scope="show",
                        )
                        is_explicit = self.anime_resolver.is_explicit_anime(probe)
                    if not (has_anime_id or is_explicit):
                        continue

                season_num, ep_num, watched_at = self._highest_watched_episode(row.get("seasons"))
                if ep_num <= 0:
                    continue
                anilist_id, mal_id = await self._resolve_anime_ids(title, year, raw_ids)
                if anilist_id is not None:
                    raw_ids["anilist"] = anilist_id
                if mal_id is not None:
                    raw_ids["mal"] = mal_id
                rating_raw = row.get("user_rating") if row.get("user_rating") is not None else show.get("user_rating")
                source_rating = (
                    rating_raw if isinstance(rating_raw, (int, float)) and not isinstance(rating_raw, bool) else None
                )

                if anilist_ready and anilist_id is not None:
                    direction = f"{source_name}_to_anilist"
                    items.append(
                        {
                            "id": f"anime:{direction}:{anilist_id}:ep{ep_num}",
                            "media_type": "show",
                            "title": title,
                            "show_title": title,
                            "year": year,
                            "season": season_num,
                            "episode": ep_num,
                            "direction": direction,
                            "sync_type": "watched",
                            "source_status": f"Ep {ep_num}",
                            "target_status": "sync progress",
                            "source_rating": source_rating,
                            "target_rating": None,
                            "ids": dict(raw_ids),
                            "watched_at": watched_at,
                        }
                    )
                if mal_ready and mal_id is not None:
                    direction = f"{source_name}_to_mal"
                    items.append(
                        {
                            "id": f"anime:{direction}:{mal_id}:ep{ep_num}",
                            "media_type": "show",
                            "title": title,
                            "show_title": title,
                            "year": year,
                            "season": season_num,
                            "episode": ep_num,
                            "direction": direction,
                            "sync_type": "watched",
                            "source_status": f"Ep {ep_num}",
                            "target_status": "sync progress",
                            "source_rating": source_rating,
                            "target_rating": None,
                            "ids": dict(raw_ids),
                            "watched_at": watched_at,
                        }
                    )
        return items

    def _resolve_rating_conflicts(
        self,
        candidates: list[dict[str, Any]],
        policy: str,
        *,
        allow_manual_skip: bool,
    ) -> tuple[list[dict[str, Any]], int, Optional[str]]:
        return resolve_rating_conflicts(self._last_diff, candidates, policy, allow_manual_skip=allow_manual_skip)

    async def execute_sync(
        self,
        item_ids: Optional[list[str]] = None,
        direction: Optional[str] = "both",
        conflict_policy: str = "manual",
        demo: bool = False,
        *,
        wait_for_completion: bool = False,
        scan_id: str | None = None,
    ) -> dict[str, Any]:
        """Execute synchronization for specified items or by direction."""
        if demo:
            target_diff = self.demo_mgr.get_demo_cross_tracker_diff()
            if item_ids:
                target_diff = [d for d in target_diff if d.get("id") in item_ids]
            elif direction and direction != "both":
                target_diff = [d for d in target_diff if d.get("direction") == direction]

            count = len(target_diff)
            return {
                "total": count,
                "current": count,
                "success": count,
                "failed": 0,
                "skipped": 0,
                "in_progress": False,
                "status": "completed",
                "message": f"Successfully synchronized {count} cross-tracker items (Demo Mode).",
            }

        if self._is_syncing or self._is_scanning:
            return {
                "status": "in_progress",
                "message": "A cross-tracker scan or sync is currently running.",
                "progress": self._sync_progress,
            }

        connection = self._connection_stamp()
        if (scan_id is not None and scan_id != self.scan_id) or (
            self._scan_connection is not None and self._scan_connection != connection
        ):
            if self._scan_connection != connection:
                self._clear_scan()
            return {"status": "error", "message": "The reconciliation scan is no longer current. Scan again."}

        # Filter candidate items from last scan
        candidates = list(self._last_diff)
        if item_ids:
            candidates = [c for c in candidates if c.get("id") in item_ids]
        elif direction and direction != "both":
            candidates = [c for c in candidates if c.get("direction") == direction]

        candidates, skipped_conflicts, conflict_error = self._resolve_rating_conflicts(
            candidates,
            conflict_policy,
            allow_manual_skip=item_ids is None,
        )
        if conflict_error:
            return {"status": "error", "message": conflict_error}

        candidates = [dict(item) for item in candidates]
        for item in candidates:
            if item.get("rating_conflict_key"):
                item["resolution_policy"] = conflict_policy

        if not candidates:
            if wait_for_completion:
                return {"status": "completed", "success": 0, "failed": 0, "manual_conflicts_skipped": skipped_conflicts}
            return {
                "status": "completed",
                "message": "No matching discrepancies to synchronize.",
                "synced_count": 0,
            }

        has_tmdb_actions = any(item.get("direction") in _TMDB_DIRECTIONS for item in candidates)
        has_simkl_actions = any(item.get("direction") in _SIMKL_DIRECTIONS for item in candidates)
        needs_trakt = any(
            item.get("direction") in (_SIMKL_DIRECTIONS | _TMDB_DIRECTIONS)
            or str(item.get("direction") or "").startswith("trakt_to_")
            for item in candidates
        )
        needs_simkl_source = any(
            str(item.get("direction") or "").startswith("simkl_to_") and item.get("direction") not in _SIMKL_DIRECTIONS
            for item in candidates
        )
        has_anilist_actions = any(str(item.get("direction") or "").endswith("_to_anilist") for item in candidates)
        has_mal_actions = any(str(item.get("direction") or "").endswith("_to_mal") for item in candidates)
        simkl_authed = bool(self.simkl and self.simkl.is_authenticated())
        if (
            (needs_trakt and not (self.trakt and self.trakt.is_authenticated()))
            or (has_tmdb_actions and not self._tmdb_ratings_ready())
            or (has_simkl_actions and not self.is_configured())
            or (needs_simkl_source and not simkl_authed)
            or (has_anilist_actions and not self._anilist_ready())
            or (has_mal_actions and not self._mal_ready())
        ):
            return {
                "status": "error",
                "message": "The source and destination trackers for these actions must be authenticated.",
            }

        total_items = len(candidates)
        self._is_syncing = True
        self._sync_progress = {
            "total": total_items,
            "current": 0,
            "success": 0,
            "failed": 0,
            "skipped": 0,
            "in_progress": True,
            "status": "running",
            "manual_conflicts_skipped": skipped_conflicts,
            "message": f"Starting cross-tracker synchronization for {total_items} items...",
        }
        self._notify_progress()

        if wait_for_completion:
            await self._run_sync_worker(candidates, connection)
            return dict(self._sync_progress)

        self.task_factory(self._run_sync_worker(candidates, connection))

        return {
            "status": "started",
            "message": f"Cross-tracker synchronization started for {total_items} items.",
            "manual_conflicts_skipped": skipped_conflicts,
            "progress": self._sync_progress,
        }

    async def _run_sync_worker(self, items: list[dict[str, Any]], connection: bytes) -> None:
        """Background worker executing batch synchronization between trackers."""
        success_ids: set[str] = set()
        failed_count = 0
        provenance_warning = False
        needs_rescan = False

        try:
            batches: dict[tuple[str, str], list[dict[str, Any]]] = {}
            for item in items:
                batches.setdefault((item["direction"], item["sync_type"]), []).append(item)

            # TMDb writes are serial. Policy can change during the pacing delay.
            for item in batches.get(("trakt_to_tmdb", "rating"), []):
                if self.tmdb is None:
                    break
                if self._sync_progress["current"]:
                    await self._sleep(0.05)
                if not self._filter_execution_items([item]):
                    continue
                ids = item.get("ids") or {}
                tmdb_id = ids.get("tmdb")
                source_rating = item.get("source_rating")
                if tmdb_id is None or source_rating is None:
                    failed_count += 1
                    self._update_progress(1, len(success_ids), failed_count)
                    continue
                response = await send_with_eligibility(
                    lambda: self._scan_write_eligibility(item, connection),
                    self.tmdb.sync_rating(
                        media_type="tv" if item.get("media_type") == "show" else "movie",
                        tmdb_id=tmdb_id,
                        rating=source_rating,
                    ),
                )
                if response.get("status") == "success":
                    success_ids.add(item["id"])
                else:
                    failed_count += 1
                self._update_progress(1, len(success_ids), failed_count)

            for direction, sync_type in _BATCH_ORDER:
                batch = self._filter_execution_items(batches.get((direction, sync_type), []))
                if not batch:
                    continue
                status = None
                try:
                    status = await self._send_tracker_batch(direction, sync_type, batch, connection=connection)
                finally:
                    if sync_type == "watched" and status not in {"success", "skipped"}:
                        attempted = {item["id"] for item in batch}
                        self._last_diff = [item for item in self._last_diff if item["id"] not in attempted]
                        needs_rescan = True
                if status == "success":
                    success_ids.update(item["id"] for item in batch)
                elif status == "skipped":
                    self._sync_progress["skipped"] += len(batch)
                else:
                    failed_count += len(batch)
                self._update_progress(len(batch), len(success_ids), failed_count)

            # Anime progress/rating writes are serial with explicit rate-limit pacing.
            anime_items = [item for item in items if item.get("direction") in _ANIME_DIRECTIONS]
            for index, item in enumerate(anime_items):
                if index > 0:
                    await self._sleep(_ANIME_PACING_SECONDS)
                if not self._filter_execution_items([item]):
                    continue
                direction = str(item.get("direction") or "")
                ids = item.get("ids") or {}
                episode = int(item.get("episode") or 0)
                if episode <= 0:
                    failed_count += 1
                    self._update_progress(1, len(success_ids), failed_count)
                    continue
                rating_failed = False
                if direction.endswith("_to_anilist"):
                    if self.anilist is None or not ids.get("anilist"):
                        failed_count += 1
                        self._update_progress(1, len(success_ids), failed_count)
                        continue
                    response = await send_with_eligibility(
                        lambda: self._scan_write_eligibility(item, connection),
                        self.anilist.update_progress(int(ids["anilist"]), episode),
                    )
                    rating = item.get("source_rating")
                    if normalize_result(response).state == "success" and rating is not None:
                        rating_item = {**item, "sync_type": "rating"}
                        if self._scan_write_eligibility(rating_item, connection).eligible:
                            await self._sleep(_ANIME_PACING_SECONDS)
                            rating_response = await send_with_eligibility(
                                lambda: self._scan_write_eligibility(rating_item, connection),
                                self.anilist.update_rating(int(ids["anilist"]), float(rating)),
                            )
                            if (
                                not (isinstance(rating_response, dict) and rating_response.get("send_blocked") is True)
                                and normalize_result(rating_response).state != "success"
                            ):
                                rating_failed = True
                else:
                    if self.mal is None or not ids.get("mal"):
                        failed_count += 1
                        self._update_progress(1, len(success_ids), failed_count)
                        continue
                    response = await send_with_eligibility(
                        lambda: self._scan_write_eligibility(item, connection),
                        self.mal.update_progress(int(ids["mal"]), episode),
                    )
                    rating = item.get("source_rating")
                    if normalize_result(response).state == "success" and rating is not None:
                        rating_item = {**item, "sync_type": "rating"}
                        if self._scan_write_eligibility(rating_item, connection).eligible:
                            await self._sleep(_ANIME_PACING_SECONDS)
                            rating_response = await send_with_eligibility(
                                lambda: self._scan_write_eligibility(rating_item, connection),
                                self.mal.update_rating(int(ids["mal"]), max(1, min(10, round(float(rating))))),
                            )
                            if (
                                not (isinstance(rating_response, dict) and rating_response.get("send_blocked") is True)
                                and normalize_result(rating_response).state != "success"
                            ):
                                rating_failed = True
                if isinstance(response, dict) and response.get("send_blocked") is True:
                    self._sync_progress["skipped"] = int(self._sync_progress.get("skipped", 0)) + 1
                elif normalize_result(response).state == "success" and not rating_failed:
                    success_ids.add(item["id"])
                else:
                    failed_count += 1
                self._update_progress(1, len(success_ids), failed_count)

            # Remove resolved items from cached diff
            resolved_conflicts = {
                conflict_group(item)
                for item in items
                if item.get("id") in success_ids and conflict_group(item) is not None
            }
            self._last_diff = [
                d
                for d in self._last_diff
                if d.get("id") not in success_ids and conflict_group(d) not in resolved_conflicts
            ]
            try:
                self._record_provenance([item for item in items if item.get("id") in success_ids])
            except Exception as exc:
                provenance_warning = True
                logger.error("Could not persist cross-sync conflict provenance: %s", exc)
            self._last_sync_time = self._clock()

            self._sync_progress["status"] = "completed"
            self._sync_progress["in_progress"] = False
            skipped_conflicts = int(self._sync_progress.get("manual_conflicts_skipped", 0))
            manual_note = (
                f" {skipped_conflicts} rating conflicts were left for manual selection." if skipped_conflicts else ""
            )
            eligibility_skips = int(self._sync_progress.get("skipped", 0))
            eligibility_note = (
                f" {eligibility_skips} items were skipped by current eligibility settings." if eligibility_skips else ""
            )
            provenance_note = " Conflict provenance could not be saved." if provenance_warning else ""
            rescan_note = " Scan again before retrying unresolved history." if needs_rescan else ""
            self._sync_progress["message"] = (
                f"Synchronization completed: {len(success_ids)} succeeded, {failed_count} failed."
                f"{manual_note}{eligibility_note}{provenance_note}{rescan_note}"
            )
            logger.info("Cross-tracker sync finished. %s", self._sync_progress["message"])

        except asyncio.CancelledError:
            self._sync_progress["status"] = "cancelled"
            self._sync_progress["in_progress"] = False
            self._sync_progress["message"] = "Cross-tracker synchronization cancelled."
            raise
        except Exception as e:
            logger.error("Error executing cross-tracker synchronization: %s", e, exc_info=True)
            self._sync_progress["status"] = "error"
            self._sync_progress["in_progress"] = False
            self._sync_progress["message"] = f"Sync failed with error: {e}"
        finally:
            self._is_syncing = False
            self._notify_progress()

    def _scan_write_eligibility(self, item: dict[str, Any], connection: bytes) -> EligibilityDecision:
        if self._connection_stamp() != connection:
            return EligibilityDecision(False, "Tracker credentials changed. Scan again.", "stale")
        return self.reconciliation_eligibility(item)

    async def _send_tracker_batch(
        self, direction: str, sync_type: str, batch: list[dict[str, Any]], *, connection: bytes | None = None
    ) -> str:
        simkl_destination = direction == "trakt_to_simkl"
        if simkl_destination:
            if self.simkl is None:
                return "failed"
            if sync_type == "watched":
                request = self.simkl.bulk_sync_history(build_simkl_history_payload(batch))
            else:
                request = self.simkl.bulk_sync_ratings(build_simkl_ratings_payload(batch))
        elif self.trakt is None:
            return "failed"
        elif sync_type == "watched":
            request = self.trakt.sync_history(build_trakt_history_payload(batch))
        else:
            request = self.trakt.sync_ratings(build_trakt_ratings_payload(batch))

        def batch_decision() -> EligibilityDecision:
            for item in batch:
                decision = (
                    self._scan_write_eligibility(item, connection)
                    if connection is not None
                    else self.reconciliation_eligibility(item)
                )
                if not decision.eligible:
                    return decision
            return EligibilityDecision(True, "Eligible for this tracker operation.", "eligible")

        response = await send_with_eligibility(batch_decision, request)
        if not isinstance(response, dict):
            return "failed"
        if response.get("send_blocked") is True:
            return "skipped"
        if not simkl_destination and sync_type == "watched":
            response = trakt_history_result(response)
        if normalize_result(response).state != "success" or response.get("error"):
            return "failed"

        result = response
        if simkl_destination and "data" in response:
            if not isinstance(response["data"], dict):
                return "failed"
            result = response["data"]
            if result.get("error"):
                return "failed"
        failures = ("not_found", "invalid", "failed", "errors")
        if any(self._has_result_entries(body.get(key)) for body in (response, result) for key in failures):
            return "failed"

        outcome_fields = ("added", "existing", "updated", "rated")
        if any(key in result for key in outcome_fields):
            confirmed = 0
            for key in outcome_fields:
                if key not in result:
                    continue
                counts = result[key]
                if not isinstance(counts, dict):
                    return "failed"
                for media_type, count in counts.items():
                    if media_type == "statuses" and simkl_destination:
                        continue
                    if not isinstance(count, int) or isinstance(count, bool) or count < 0:
                        return "failed"
                    confirmed += count
            return "success" if confirmed == len(batch) else "failed"

        # Simkl's success status confirms the complete request when it omits
        # item-count buckets. Trakt responses require an explicit item result.
        if simkl_destination and "data" not in response and response.get("status") == "success":
            return "success"
        return "failed"

    @staticmethod
    def _has_result_entries(value: Any) -> bool:
        if isinstance(value, dict):
            return any(CrossTrackerSyncManager._has_result_entries(item) for item in value.values())
        if isinstance(value, list):
            return bool(value)
        if isinstance(value, int) and not isinstance(value, bool):
            return value > 0
        return bool(value)

    def _update_progress(self, batch_size: int, success: int, failed: int) -> None:
        self._sync_progress["current"] += batch_size
        self._sync_progress["success"] = success
        self._sync_progress["failed"] = failed
        self._sync_progress["message"] = (
            f"Synchronizing items ({self._sync_progress['current']}/{self._sync_progress['total']})..."
        )
        self._notify_progress()

    def reconciliation_eligibility(self, item: dict[str, Any]) -> EligibilityDecision:
        """Use the same destination and media checks for scans and write batches."""
        if self.eligibility is None:
            return EligibilityDecision(True, "Eligible for synchronization.", "eligible")
        direction = str(item.get("direction") or "")
        destination = direction.rsplit("_to_", 1)[-1]
        capability = "ratings" if item.get("sync_type") == "rating" else "history"
        media_type = str(item.get("media_type") or "movie")
        media = ParsedMedia(
            event="cross_tracker_sync",
            username="",
            media_type=media_type,
            title=str(item.get("title") or ""),
            show_title=item.get("show_title"),
            year=item.get("year"),
            season=item.get("season"),
            episode=item.get("episode"),
            duration_ms=item.get("duration_ms"),
            library_section_title=item.get("library_section_title"),
            file_path=item.get("file_path"),
            ids=dict(item.get("ids") or {}),
        )
        if capability == "history":
            decision = self.eligibility.saved_viewing(media, occurred_at=item.get("watched_at"))
            if not decision.eligible:
                return decision
            if direction in _ANIME_DIRECTIONS and self.eligibility._anime_progress_guard is not None:
                ids = item.get("ids") or {}
                resolved: dict[str, Any] = {
                    "anilist_id": ids.get("anilist"),
                    "mal_id": ids.get("mal"),
                }
                try:
                    allowed = bool(self.eligibility._anime_progress_guard(media, resolved))
                except Exception:
                    allowed = False
                if not allowed:
                    return EligibilityDecision(False, "Cumulative viewing progress was withheld.", "viewing_excluded")
            return self.eligibility.destination(destination, capability, media_type)
        return self.eligibility.execution(media, destination, capability)

    def _filter_execution_items(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Recheck destination and media rules immediately before a sync batch."""
        allowed: list[dict[str, Any]] = []
        skipped = 0
        for item in items:
            decision = self.reconciliation_eligibility(item)
            if decision.eligible:
                allowed.append(item)
            else:
                skipped += 1
                logger.debug("Cross-tracker action held by eligibility policy (%s).", decision.code)
        if skipped:
            self._sync_progress["skipped"] = int(self._sync_progress.get("skipped", 0)) + skipped
            self._sync_progress["current"] += skipped
        return allowed
