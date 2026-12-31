"""Sonarr/Radarr acquisition handlers and route registration."""

import asyncio
import secrets
import time
from collections.abc import Callable, Mapping
from typing import Any, Optional
from urllib.parse import quote, urlsplit

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app.services.connection_target import connection_target
from app.services.list_sources import ListSourceError


class ArrListSourceRequest(BaseModel):
    id: Optional[str] = None
    source_type: str
    name: str
    enabled: bool = True
    list_slug: Optional[str] = None
    username: Optional[str] = None
    url: Optional[str] = None
    root_folder: Optional[str] = None
    quality_profile_id: Optional[int] = None
    tags: list[int] = []

    model_config = {"extra": "ignore"}


class ArrTestConnectionRequest(BaseModel):
    app: Optional[str] = "sonarr"
    url: Optional[str] = None
    api_key: Optional[str] = None


class ArrAddRequest(BaseModel):
    type: str
    item_data: dict[str, Any]
    root_folder_path: Optional[str] = None
    quality_profile_id: Optional[int] = None
    monitored: bool = True
    monitor_option: str = "all"
    search_now: bool = True
    enable_cowatch: bool = False
    tags: list[int] = []
    minimum_availability: Optional[str] = None

    model_config = {"extra": "ignore"}


class ArrReleaseGrabRequest(BaseModel):
    type: str
    guid: str
    indexer_id: int

    model_config = {"extra": "ignore"}


_VALID_MINIMUM_AVAILABILITY = frozenset({"announced", "inCinemas", "released"})


def _build_arr_item_url(kind: str, base_url: str, data: dict[str, Any]) -> Optional[str]:
    clean_base = str(base_url or "").strip()
    if not clean_base:
        return None
    parts = urlsplit(clean_base)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        return None
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    try:
        port = parts.port
    except ValueError:
        return None
    netloc = f"{host}:{port}" if port is not None else host
    sanitized_base = f"{parts.scheme}://{netloc}{parts.path.rstrip('/')}"
    if kind == "movie":
        slug = data.get("tmdbId") or data.get("titleSlug")
        if slug:
            return f"{sanitized_base}/movie/{quote(str(slug), safe='')}"
    elif kind == "series":
        slug = data.get("titleSlug")
        if slug:
            return f"{sanitized_base}/series/{quote(str(slug), safe='')}"
    return None


class AcquisitionHandlers:
    """Acquisition endpoint behavior with application dependencies supplied explicitly."""

    def __init__(
        self,
        *,
        config: Any,
        arr_bridge: Any,
        settings_mgr: Any,
        cowatch_mgr: Any,
        is_admin_request: Callable[[Request], bool],
        watch_list_actor: Callable[[Request], Any],
        sonarr_client: Any,
        radarr_client: Any,
        overseerr_client: Any,
        ecosystem_clients: Mapping[str, Any],
        logger: Any,
        monotonic: Callable[[], float] | None = None,
    ) -> None:
        self.monotonic = monotonic or (lambda: time.monotonic())
        self.config = config
        self.arr_bridge = arr_bridge
        self.settings_mgr = settings_mgr
        self.cowatch_mgr = cowatch_mgr
        self.is_admin_request = is_admin_request
        self.watch_list_actor = watch_list_actor
        self.sonarr_client = sonarr_client
        self.radarr_client = radarr_client
        self.overseerr_client = overseerr_client
        self.ecosystem_clients = ecosystem_clients
        self.logger = logger
        self._config_cache: dict[str, Any] = {"expires_at": 0.0, "data": None}

    def invalidate_config_cache(self) -> None:
        self._config_cache.update({"expires_at": 0.0, "data": None})

    async def lookup_media(self, request: Request, type: str, term: str) -> dict[str, Any]:
        """Search the Sonarr/Radarr catalog and flag items already in the library."""
        if request.query_params.get("demo") == "true":
            return {"results": []}
        self.watch_list_actor(request)
        kind, search = type.strip().lower(), term.strip()[:120]
        if kind not in {"series", "movie"}:
            raise HTTPException(status_code=400, detail="type must be 'series' or 'movie'")
        if not search:
            return {"results": []}
        client = self.arr_bridge.sonarr if kind == "series" else self.arr_bridge.radarr
        if not client.is_configured:
            return {"results": [], "configured": False}
        candidates = await self.arr_bridge.lookup_media(kind, search)
        library = await (
            self.arr_bridge.sonarr.get_series() if kind == "series" else self.arr_bridge.radarr.get_movies()
        )
        by_ext: dict[int, int] = {}
        by_imdb: dict[str, int] = {}
        by_title: dict[str, int] = {}
        ext_key = "tvdbId" if kind == "series" else "tmdbId"
        for entry in library:
            entry_id = entry.get("id")
            if entry_id is None:
                continue
            try:
                int_id = int(entry_id)
            except (TypeError, ValueError):
                continue
            ext_val = entry.get(ext_key)
            if ext_val is not None:
                try:
                    by_ext[int(ext_val)] = int_id
                except (TypeError, ValueError):
                    pass
            imdb_val = str(entry.get("imdbId") or "").strip().lower()
            if imdb_val:
                by_imdb[imdb_val] = int_id
            title_val = str(entry.get("title") or "").strip().lower()
            if title_val:
                by_title[title_val] = int_id

        is_admin = self.is_admin_request(request)
        results = []
        for item in candidates[:20]:
            title = str(item.get("title") or "").strip()
            if not title:
                continue
            library_id: int | None = None
            raw_ext = item.get(ext_key)
            if raw_ext is not None:
                try:
                    library_id = by_ext.get(int(raw_ext))
                except (TypeError, ValueError):
                    library_id = None
            if library_id is None:
                imdb_val = str(item.get("imdbId") or "").strip().lower()
                if imdb_val:
                    library_id = by_imdb.get(imdb_val)
            if library_id is None:
                library_id = by_title.get(title.lower())
            exists = library_id is not None
            if kind == "series":
                external_id, network = item.get("tvdbId"), item.get("network") or ""
            else:
                external_id, network = item.get("tmdbId"), item.get("studio") or ""
            images = item.get("images") or []
            poster = next(
                (img.get("remoteUrl") or img.get("url") for img in images if img.get("coverType") == "poster"), None
            )
            results.append(
                {
                    "title": title,
                    "year": item.get("year"),
                    "overview": item.get("overview", ""),
                    "network": network,
                    "poster_url": poster,
                    "in_library": exists,
                    "library_id": library_id if is_admin else None,
                    "payload": item,
                    "external_id": external_id,
                }
            )
        return {"results": results, "configured": True}

    async def get_config(self, request: Request) -> Any:
        """Return configured root folders, quality profiles, and tags for both services."""
        if request.query_params.get("demo") == "true":
            return {
                "sonarr": {
                    "configured": True,
                    "root_folders": [{"path": "/tv"}],
                    "quality_profiles": [{"id": 1, "name": "HD-1080p"}, {"id": 2, "name": "Ultra-HD"}],
                    "tags": [{"id": 1, "label": "compact"}],
                    "default_root": "/tv",
                    "default_profile": 1,
                },
                "radarr": {
                    "configured": True,
                    "root_folders": [{"path": "/movies"}],
                    "quality_profiles": [{"id": 1, "name": "HD-1080p"}, {"id": 2, "name": "Ultra-HD"}],
                    "tags": [{"id": 1, "label": "no-remux"}],
                    "default_root": "/movies",
                    "default_profile": 1,
                },
                "search_on_add": True,
                "co_watch_user": None,
            }
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        cached = self._config_cache.get("data")
        if cached is not None and self.monotonic() < self._config_cache["expires_at"]:
            return cached
        arr_settings = self.settings_mgr.get_arr_settings(mask=False)

        async def details(client: Any, root_default: Any, profile_default: Any) -> dict[str, Any]:
            if not client.is_configured:
                return {
                    "configured": False,
                    "root_folders": [],
                    "quality_profiles": [],
                    "tags": [],
                    "default_root": root_default,
                    "default_profile": profile_default,
                }
            folders, profiles, tags = await asyncio.gather(
                client.get_root_folders(),
                client.get_quality_profiles(),
                client.get_tags(),
            )
            return {
                "configured": True,
                "root_folders": folders,
                "quality_profiles": profiles,
                "tags": tags,
                "default_root": root_default,
                "default_profile": profile_default,
            }

        config = {
            "sonarr": await details(
                self.arr_bridge.sonarr,
                arr_settings.get("sonarr_root_folder"),
                arr_settings.get("sonarr_quality_profile_id"),
            ),
            "radarr": await details(
                self.arr_bridge.radarr,
                arr_settings.get("radarr_root_folder"),
                arr_settings.get("radarr_quality_profile_id"),
            ),
            "search_on_add": bool(arr_settings.get("search_on_add", self.config.SEARCH_ON_ADD)),
            "co_watch_user": self.config.CO_WATCH_USER or None,
        }
        self._config_cache.update({"expires_at": self.monotonic() + 300.0, "data": config})
        return config

    async def add_media(self, payload: ArrAddRequest, request: Request) -> dict[str, Any]:
        """Add a selected catalog item and optionally enroll a show for Co-Watch."""
        if request.query_params.get("demo") == "true":
            return {"status": "ok", "success": True, "cowatch_enrolled": False, "item_url": None, "item_id": 1}
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        csrf_cookie, csrf_header = request.cookies.get("csrf_token", ""), request.headers.get("x-csrf-token", "")
        if not csrf_cookie or not csrf_header or not secrets.compare_digest(csrf_cookie, csrf_header):
            raise HTTPException(status_code=403, detail="CSRF token missing or invalid")
        kind = payload.type.strip().lower()
        if kind not in {"series", "movie"}:
            raise HTTPException(status_code=400, detail="type must be 'series' or 'movie'")
        if kind == "series" and payload.enable_cowatch and not self.config.CO_WATCH_USER:
            raise HTTPException(status_code=400, detail="Co-Watch enrollment requires a configured partner account")
        min_avail = payload.minimum_availability
        if min_avail is not None and min_avail not in _VALID_MINIMUM_AVAILABILITY:
            raise HTTPException(
                status_code=400,
                detail="minimum_availability must be one of 'announced', 'inCinemas', or 'released'",
            )
        tags = [int(t) for t in payload.tags if isinstance(t, int) and not isinstance(t, bool) and t > 0]
        item = payload.item_data
        title = str(item.get("title") or "").strip()
        if not title:
            raise HTTPException(status_code=400, detail="Selected item is missing a title")
        result = await self.arr_bridge.acquire_media(
            kind,
            item,
            root_folder_path=payload.root_folder_path,
            quality_profile_id=payload.quality_profile_id,
            monitored=payload.monitored,
            search_now=payload.search_now,
            monitor_option=payload.monitor_option,
            tags=tags or None,
            minimum_availability=min_avail if kind == "movie" else None,
        )
        if not result.get("success"):
            self.logger.warning(
                "Interactive *Arr addition failed for %s item (service=%s)",
                kind,
                "Sonarr" if kind == "series" else "Radarr",
            )
            raise HTTPException(
                status_code=400,
                detail="The item could not be added. Check the *Arr service connection and configuration.",
            )
        enrolled = False
        if kind == "series" and payload.enable_cowatch:
            self.cowatch_mgr.add_show(title)
            enrolled = True
        self.logger.info(
            "Interactive media acquisition completed (type=%s, service=%s, co-watch=%s)",
            kind,
            "Sonarr" if kind == "series" else "Radarr",
            enrolled,
        )
        data = result.get("data") if isinstance(result.get("data"), dict) else {}
        client = self.arr_bridge.sonarr if kind == "series" else self.arr_bridge.radarr
        return {
            "status": "ok",
            "success": True,
            "title": title,
            "service": "Sonarr" if kind == "series" else "Radarr",
            "cowatch_enrolled": enrolled,
            "item_id": data.get("id"),
            "item_url": _build_arr_item_url(kind, client.base_url, data),
        }

    async def get_releases(
        self,
        request: Request,
        type: str,
        item_id: int,
        season_number: Optional[int] = None,
    ) -> dict[str, Any]:
        """Search available Sonarr/Radarr releases for interactive picking."""
        kind = (type or "").strip().lower()
        if request.query_params.get("demo") == "true":
            return {
                "releases": [
                    {
                        "guid": "demo-release-1",
                        "indexer_id": 1,
                        "indexer": "ExampleIndexer",
                        "title": "Sample.Title.2024.1080p.WEB-DL.DDP5.1.x264",
                        "quality": "WEBDL-1080p",
                        "size_bytes": int(4.2 * 1024**3),
                        "seeders": 85,
                        "leechers": 12,
                        "protocol": "torrent",
                        "age_days": 14,
                        "custom_format_score": 100,
                        "rejected": False,
                        "rejections": [],
                        "languages": ["English"],
                    },
                    {
                        "guid": "demo-release-2",
                        "indexer_id": 1,
                        "indexer": "ExampleIndexer",
                        "title": "Sample.Title.2024.2160p.REMUX.HEVC.TrueHD.7.1",
                        "quality": "Remux-2160p",
                        "size_bytes": int(32.0 * 1024**3),
                        "seeders": 2,
                        "leechers": 4,
                        "protocol": "torrent",
                        "age_days": 45,
                        "custom_format_score": -50,
                        "rejected": True,
                        "rejections": ["Exceeds maximum size for profile", "Below minimum seeders"],
                        "languages": ["English"],
                    },
                    {
                        "guid": "demo-release-3",
                        "indexer_id": 2,
                        "indexer": "SecondIndexer",
                        "title": "Sample.Title.2024.1080p.BluRay.x264.DTS",
                        "quality": "Bluray-1080p",
                        "size_bytes": int(9.5 * 1024**3),
                        "seeders": 42,
                        "leechers": 5,
                        "protocol": "torrent",
                        "age_days": 30,
                        "custom_format_score": 50,
                        "rejected": False,
                        "rejections": [],
                        "languages": ["English"],
                    },
                ]
            }
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        if kind not in {"series", "movie"}:
            raise HTTPException(status_code=400, detail="type must be 'series' or 'movie'")
        if item_id <= 0:
            raise HTTPException(status_code=400, detail="item_id must be a positive integer")
        if season_number is not None and season_number < 0:
            raise HTTPException(status_code=400, detail="season_number must be zero or a positive integer")
        try:
            if kind == "movie":
                releases = await self.arr_bridge.radarr.get_releases(item_id)
            else:
                releases = await self.arr_bridge.sonarr.get_releases(item_id, season_number=season_number)
        except RuntimeError as exc:
            self.logger.warning("Interactive release search failed (service=%s): %s", kind, exc.__class__.__name__)
            raise HTTPException(status_code=502, detail="Could not retrieve releases from the *Arr service.") from exc
        return {"releases": releases}

    async def grab_release(self, payload: ArrReleaseGrabRequest, request: Request) -> dict[str, Any]:
        """Instruct Sonarr/Radarr to grab a chosen release."""
        kind = (payload.type or "").strip().lower()
        if request.query_params.get("demo") == "true":
            return {"status": "ok", "success": True, "service": "Radarr" if kind == "movie" else "Sonarr"}
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        csrf_cookie, csrf_header = request.cookies.get("csrf_token", ""), request.headers.get("x-csrf-token", "")
        if not csrf_cookie or not csrf_header or not secrets.compare_digest(csrf_cookie, csrf_header):
            raise HTTPException(status_code=403, detail="CSRF token missing or invalid")
        if kind not in {"series", "movie"}:
            raise HTTPException(status_code=400, detail="type must be 'series' or 'movie'")
        if not payload.guid.strip():
            raise HTTPException(status_code=400, detail="Release guid is required")
        if payload.indexer_id <= 0:
            raise HTTPException(status_code=400, detail="indexer_id must be a positive integer")
        client = self.arr_bridge.radarr if kind == "movie" else self.arr_bridge.sonarr
        result = await client.grab_release(payload.guid.strip(), payload.indexer_id)
        if not result.get("success"):
            raise HTTPException(status_code=400, detail="The *Arr service could not grab the selected release.")
        return {"status": "ok", "success": True, "service": "Radarr" if kind == "movie" else "Sonarr"}

    async def test_connection(self, payload: ArrTestConnectionRequest, request: Request) -> Any:
        """Test Sonarr, Radarr, or Overseerr/Jellyseerr using supplied or saved settings."""
        app_type = (payload.app or "sonarr").lower().strip()
        if request.query_params.get("demo") == "true":
            ver = "4.0.9" if app_type == "sonarr" else ("5.9.1" if app_type == "radarr" else "1.33.2")
            return {"status": "connected", "app": app_type, "version": ver}
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        arr_cfg = self.settings_mgr.get_arr_settings(mask=False)
        provider = "overseerr" if app_type == "jellyseerr" else app_type
        factories = {"sonarr": self.sonarr_client, "radarr": self.radarr_client, "overseerr": self.overseerr_client}
        factory = factories.get(provider)
        if factory is None:
            raise HTTPException(status_code=400, detail=f"Invalid app '{payload.app}'")
        target_url, target_key = connection_target(
            payload.url,
            None if self.settings_mgr._is_masked(payload.api_key) else payload.api_key,
            saved_url=arr_cfg.get(f"{provider}_url") or "",
            saved_credential=arr_cfg.get(f"{provider}_api_key") or "",
        )
        client = factory(base_url=target_url, api_key=target_key)
        try:
            return await client.check_connection()
        finally:
            await client.close()

    async def get_status(self, request: Request) -> Any:
        """Return Sonarr/Radarr and Trakt Watchlist automation status."""
        demo = request.query_params.get("demo") == "true"
        if not demo and not self.is_admin_request(request):
            return self.arr_bridge.get_public_arr_status()
        return await self.arr_bridge.get_status(demo=demo)

    async def trigger_sync(self, request: Request) -> Any:
        """Run a Trakt Watchlist synchronization into Sonarr and Radarr."""
        demo = request.query_params.get("demo") == "true"
        if not demo and not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        return await self.arr_bridge.sync_watchlist(demo=demo)

    async def get_ecosystem_status(self, request: Request) -> Any:
        """Return current media server and tracker ecosystem status."""
        demo = request.query_params.get("demo") == "true"
        if not demo and not self.is_admin_request(request):
            return self.arr_bridge.get_public_ecosystem_status()
        return await self.arr_bridge.get_ecosystem_status(demo=demo, **self.ecosystem_clients)

    async def list_sources(self, request: Request) -> dict[str, Any]:
        """Return configured Content Bridge list sources."""
        if request.query_params.get("demo") == "true":
            return {
                "sources": [
                    {
                        "id": "demo-trakt-watchlist",
                        "source_type": "trakt_watchlist",
                        "name": "Trakt Watchlist",
                        "enabled": True,
                        "root_folder": None,
                        "quality_profile_id": None,
                        "tags": [],
                    },
                    {
                        "id": "demo-simkl-ptw",
                        "source_type": "simkl_watchlist",
                        "name": "Simkl Plan to Watch",
                        "enabled": True,
                        "root_folder": None,
                        "quality_profile_id": None,
                        "tags": [1],
                    },
                ]
            }
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        return {"sources": self.settings_mgr.get_arr_list_sources()}

    async def upsert_source(self, payload: ArrListSourceRequest, request: Request) -> dict[str, Any]:
        """Create or update a Content Bridge list source."""
        if request.query_params.get("demo") == "true":
            return {"status": "ok", "sources": [payload.model_dump()]}
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        try:
            sources = await asyncio.to_thread(
                self.settings_mgr.upsert_arr_list_source, payload.model_dump(exclude_none=True)
            )
        except ListSourceError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"status": "ok", "sources": sources}

    async def delete_source(self, source_id: str, request: Request) -> dict[str, Any]:
        """Delete a Content Bridge list source by ID."""
        if request.query_params.get("demo") == "true":
            return {"status": "deleted", "id": source_id}
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        removed = self.settings_mgr.delete_arr_list_source(source_id)
        if not removed:
            raise HTTPException(status_code=404, detail="List source not found")
        return {"status": "deleted", "id": source_id}


_ROUTES = (
    ("/api/arr/lookup", "lookup_arr_media", ["GET"]),
    ("/api/arr/config", "get_arr_acquisition_config", ["GET"]),
    ("/api/arr/add", "add_arr_media", ["POST"]),
    ("/api/arr/releases", "get_arr_releases", ["GET"]),
    ("/api/arr/releases/grab", "grab_arr_release", ["POST"]),
    ("/api/arr/test-connection", "test_arr_connection", ["POST"]),
    ("/api/arr/status", "get_arr_status", ["GET"]),
    ("/api/arr/sync", "trigger_arr_sync", ["POST"]),
    ("/api/arr/sources", "list_arr_sources", ["GET"]),
    ("/api/arr/sources", "upsert_arr_source", ["POST"]),
    ("/api/arr/sources/{source_id}", "delete_arr_source", ["DELETE"]),
    ("/api/ecosystem", "get_ecosystem_status", ["GET"]),
)


def create_router(handlers: Mapping[str, Any]) -> APIRouter:
    router = APIRouter(tags=["Acquisition"])
    for path, name, methods in _ROUTES:
        if name not in handlers:
            raise ValueError(f"Missing acquisition route handler: {name}")
        router.add_api_route(path, handlers[name], methods=methods, name=name)
    return router
