"""Watch List availability, acquisition request, and Trakt/Simkl watchlist helpers."""

from __future__ import annotations

import asyncio
import secrets
from datetime import timezone
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException, Request

from app.plex_parser import ParsedMedia as _ParsedMedia
from app.services.watch_list_manager import WatchListError

if TYPE_CHECKING:
    from app.runtime import WatchlistRequest


async def _run_watch_list_auto_action(self: Any, action: str, item: dict[str, Any]) -> dict[str, str]:
    """Run an explicitly owner-enabled action without undoing a successful list addition."""
    ids = item.get("ids") or {}
    if action == "request":
        try:
            raw_tmdb = ids.get("tmdb")
            if raw_tmdb is None:
                raise ValueError
            tmdb_id = int(raw_tmdb)
            if tmdb_id <= 0:
                raise ValueError
        except (TypeError, ValueError):
            return {"status": "skipped", "reason": "A TMDb ID is required"}
        if not (self.settings_mgr.is_overseerr_enabled() and self.arr_bridge.overseerr.is_configured):
            return {"status": "skipped", "reason": "Overseerr/Jellyseerr is not enabled and configured"}
        media_type = "movie" if item["media_type"] == "movie" else "tv"
        try:
            if await self.arr_bridge.overseerr.has_media(media_type, tmdb_id):
                return {"status": "skipped", "reason": "Already requested or available"}
            result = await self.arr_bridge.overseerr.request_media(
                media_type, tmdb_id, seasons="all" if media_type == "tv" else None
            )
            if result.get("skipped"):
                return {"status": "skipped", "reason": "Already requested or available"}
            if result.get("success"):
                return {"status": "requested", "reason": "Approval is managed by Overseerr/Jellyseerr"}
            return {"status": "failed", "reason": "The request service did not accept this item"}
        except Exception:
            self.logger.warning("Automatic watch-list request failed")
            return {"status": "failed", "reason": "The request service could not be reached"}

    if action == "acquire":
        is_movie = item["media_type"] == "movie"
        media_type = "movie" if is_movie else "series"
        client = self.arr_bridge.radarr if is_movie else self.arr_bridge.sonarr
        provider_key = "tmdb" if is_movie else "tvdb"
        native_key = "tmdbId" if is_movie else "tvdbId"
        try:
            target_id = ids.get(provider_key)
            if target_id is None and ids.get("imdb") is None:
                return {"status": "skipped", "reason": "A matching provider ID is required"}
            if not client.is_configured:
                return {"status": "skipped", "reason": f"{'Radarr' if is_movie else 'Sonarr'} is not configured"}
            candidates = await self.arr_bridge.lookup_media(media_type, item["title"])
            match = next(
                (
                    candidate
                    for candidate in candidates
                    if (target_id is not None and self._id_matches(target_id, candidate.get(native_key)))
                    or self._id_matches(ids.get("imdb"), candidate.get("imdbId"))
                ),
                None,
            )
            if not match:
                return {"status": "skipped", "reason": "No exact catalog match was found"}
            already_added = await (
                self.arr_bridge.radarr.has_movie(tmdb_id=ids.get("tmdb"), imdb_id=ids.get("imdb"))
                if is_movie
                else self.arr_bridge.sonarr.has_series(tvdb_id=ids.get("tvdb"), imdb_id=ids.get("imdb"))
            )
            if already_added:
                return {"status": "skipped", "reason": "Already in the library"}
            settings = self.settings_mgr.get_arr_settings(mask=False)
            service = "radarr" if is_movie else "sonarr"
            root = settings.get(f"{service}_root_folder")
            profile = settings.get(f"{service}_quality_profile_id")
            if not root or not profile:
                return {
                    "status": "skipped",
                    "reason": f"Set the {service.title()} root folder and quality profile first",
                }
            result = await self.arr_bridge.acquire_media(
                media_type,
                match,
                root_folder_path=root,
                quality_profile_id=profile,
                monitored=True,
                search_now=bool(settings.get("search_on_add", True)),
                monitor_option="all",
            )
            if result.get("success"):
                return {"status": "acquired", "reason": f"Added to {service.title()} using its configured defaults"}
            return {"status": "failed", "reason": f"{service.title()} could not add the item"}
        except Exception:
            self.logger.warning(
                "Automatic watch-list acquisition failed (service=%s)", "Radarr" if is_movie else "Sonarr"
            )
            return {"status": "failed", "reason": "The library service could not complete the acquisition"}
    return {"status": "skipped", "reason": "Automatic actions are disabled"}


async def refresh_watch_list_availability(self: Any, list_id: str, request: Request) -> Any:
    """Refresh per-item status from configured Sonarr, Radarr, and Overseerr services."""
    principal = self._watch_list_actor(request, mutate=True)
    self._require_watch_list_access(list_id, principal)
    watch_list = self.watch_list_mgr._find(list_id)
    items = watch_list.get("items", [])
    sonarr_items: list[dict[str, Any]] = []
    radarr_items: list[dict[str, Any]] = []
    sonarr_state = "not_configured"
    radarr_state = "not_configured"
    if self.arr_bridge.sonarr.is_configured:
        sonarr_state = "unavailable"
        try:
            if (await self.arr_bridge.sonarr.check_connection()).get("status") == "connected":
                sonarr_items = await self.arr_bridge.sonarr.get_series()
                sonarr_state = "connected"
        except Exception:
            self.logger.warning("Sonarr availability check failed")
    if self.arr_bridge.radarr.is_configured:
        radarr_state = "unavailable"
        try:
            if (await self.arr_bridge.radarr.check_connection()).get("status") == "connected":
                radarr_items = await self.arr_bridge.radarr.get_movies()
                radarr_state = "connected"
        except Exception:
            self.logger.warning("Radarr availability check failed")

    request_enabled = bool(self.settings_mgr.is_overseerr_enabled() and self.arr_bridge.overseerr.is_configured)
    overseerr_state = "not_configured"
    if request_enabled:
        overseerr_state = "unavailable"
        try:
            if (await self.arr_bridge.overseerr.check_connection()).get("status") == "connected":
                overseerr_state = "connected"
        except Exception:
            self.logger.warning("Overseerr availability check failed")

    async def lookup_request_status(item: dict[str, Any], semaphore: asyncio.Semaphore) -> tuple[str, str]:
        ids = item.get("ids") or {}
        try:
            raw_tmdb = ids.get("tmdb")
            if raw_tmdb is None:
                raise ValueError
            tmdb_id = int(raw_tmdb)
            if tmdb_id <= 0:
                raise ValueError
        except (TypeError, ValueError):
            return item["id"], "unknown"
        async with semaphore:
            try:
                details = await self.arr_bridge.overseerr.get_media_details(
                    "movie" if item.get("media_type") == "movie" else "tv", tmdb_id
                )
                media_info = (details or {}).get("mediaInfo") or {}
                status = media_info.get("status")
                return item["id"], (
                    {2: "requested", 3: "requested", 4: "partially_available", 5: "available"}.get(status, "missing")
                    if isinstance(status, int)
                    else "missing"
                )
            except Exception:
                self.logger.warning("Overseerr availability lookup failed for a watch-list item")
                return item["id"], "unavailable"

    request_results: dict[str, str] = {}
    if request_enabled and overseerr_state == "connected":
        request_semaphore = asyncio.Semaphore(5)
        # Keep both the number of live requests and each gather batch bounded for large lists.
        for batch_start in range(0, len(items), 100):
            batch = [item for item in items[batch_start : batch_start + 100] if (item.get("ids") or {}).get("tmdb")]
            results = await asyncio.gather(*(lookup_request_status(item, request_semaphore) for item in batch))
            request_results.update(results)

    checked_at = self.now(timezone.utc).isoformat()
    snapshots: dict[str, dict[str, Any]] = {}
    for item in items:
        ids = item.get("ids") or {}
        media_type = item.get("media_type")
        is_movie = media_type == "movie"
        service_name = "radarr" if is_movie else "sonarr"
        service_state = radarr_state if is_movie else sonarr_state
        catalog = radarr_items if is_movie else sonarr_items
        provider_id = "tmdb" if is_movie else "tvdb"
        native_key = "tmdbId" if is_movie else "tvdbId"
        matching = next(
            (
                entry
                for entry in catalog
                if (
                    self._id_matches(ids.get(provider_id), entry.get(native_key))
                    or self._id_matches(ids.get("imdb"), entry.get("imdbId"))
                )
            ),
            None,
        )
        if service_state == "not_configured":
            service_result = "not_configured"
        elif service_state == "unavailable":
            service_result = "unavailable"
        elif matching:
            stats = matching.get("statistics") or {}
            has_files = bool(matching.get("hasFile") or stats.get("episodeFileCount", 0))
            service_result = "available" if has_files else "in_library"
        else:
            has_matching_id = bool(ids.get(provider_id) or ids.get("imdb"))
            service_result = "missing" if has_matching_id else "unknown"

        if not request_enabled:
            request_result = "not_configured"
        elif overseerr_state != "connected":
            request_result = "unavailable"
        else:
            request_result = request_results.get(item["id"], "unknown")

        candidates = [service_result, request_result]
        status: str | None = next(
            (state for state in ("available", "partially_available", "requested", "in_library") if state in candidates),
            None,
        )
        if status is None:
            status = "missing" if "missing" in candidates else "unknown"
        snapshots[item["id"]] = {
            "status": status,
            "checked_at": checked_at,
            "services": {service_name: service_result, "overseerr": request_result},
        }

    saved = self._watch_list_operation(lambda: self.watch_list_mgr.set_availability(list_id, snapshots))
    return {
        "status": "ok",
        "checked_count": len(snapshots),
        "checked_at": checked_at,
        "availability": {item["id"]: item.get("availability") for item in saved["items"]},
    }


async def request_watch_list_item(self: Any, list_id: str, item_id: str, request: Request) -> Any:
    """Submit one selected movie/show to the configured Overseerr/Jellyseerr instance."""
    if not self.is_admin_request(request):
        raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
    csrf_cookie = request.cookies.get("csrf_token", "")
    csrf_header = request.headers.get("x-csrf-token", "")
    if not csrf_cookie or not csrf_header or not secrets.compare_digest(csrf_cookie, csrf_header):
        raise HTTPException(status_code=403, detail="CSRF token missing or invalid")
    try:
        item = next(item for item in self.watch_list_mgr._find(list_id)["items"] if item["id"] == item_id)
    except (WatchListError, StopIteration) as exc:
        raise HTTPException(status_code=404, detail="Watch-list item not found") from exc
    if not (self.settings_mgr.is_overseerr_enabled() and self.arr_bridge.overseerr.is_configured):
        raise HTTPException(status_code=409, detail="Overseerr/Jellyseerr requests are not enabled and configured")
    tmdb_raw = (item.get("ids") or {}).get("tmdb")
    try:
        if tmdb_raw is None:
            raise ValueError
        tmdb_id = int(tmdb_raw)
        if tmdb_id <= 0:
            raise ValueError
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="This item needs a TMDb ID before it can be requested")
    media_type = "movie" if item["media_type"] == "movie" else "tv"
    if await self.arr_bridge.overseerr.has_media(media_type, tmdb_id):
        return {"status": "skipped", "reason": "Already requested, processing, or available"}
    result = await self.arr_bridge.overseerr.request_media(
        media_type, tmdb_id, seasons="all" if media_type == "tv" else None
    )
    if not result.get("success"):
        raise HTTPException(
            status_code=400,
            detail="The request service could not accept this item. Check its status and request permissions.",
        )
    if result.get("skipped"):
        return {"status": "skipped", "reason": "Already requested or available"}
    return {
        "status": "requested",
        "service": "Jellyseerr" if "jellyseerr" in self.arr_bridge.overseerr.base_url.lower() else "Overseerr",
        "approval_flow": "managed_by_request_service",
    }


async def add_to_watchlist(self: Any, payload: WatchlistRequest, request: Request) -> Any:
    if request and request.query_params.get("demo") == "true":
        return {
            "status": "success",
            "result": {
                "added": {
                    "movies": 1 if payload.media_type == "movie" else 0,
                    "shows": 1 if payload.media_type != "movie" else 0,
                }
            },
        }
    if not self.is_admin_request(request):
        raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
    if not self.trakt.is_authenticated():
        raise HTTPException(status_code=400, detail="Trakt is not authenticated")

    item: dict[str, Any] = {"title": payload.title}
    if payload.year:
        item["year"] = payload.year
    if payload.ids:
        item["ids"] = payload.ids

    if payload.media_type == "movie":
        watchlist_payload = {"movies": [item]}
    else:
        watchlist_payload = {"shows": [item]}

    media = _ParsedMedia(
        event="watchlist.retry",
        username="default",
        media_type=payload.media_type,
        title=payload.title,
    )
    res = await self.multi_tracker.eligibility.send(
        media, "trakt", "watchlist", self.trakt.sync_watchlist(watchlist_payload)
    )
    if self.is_temporary_error(res):
        self.queue_mgr.enqueue(
            "sync_watchlist",
            watchlist_payload,
            error=str(res.get("error", "")),
            eligibility_media=media,
            source_service="dashboard",
        )
    return {"status": "success", "result": res}
