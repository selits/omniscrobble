"""Base MediaBrowser (Jellyfin & Emby) REST API client for two-way library reconciliation."""

import asyncio
import logging
import math
from typing import Any, Optional

import httpx

from app.clocks import Clock, resolve_clock
from app.jellyfin_parser import _extract_provider_ids
from app.media_identity import IdentityIndex, find_unique_media, identifier, mapping, match_identity
from app.services.eligibility import require_media_send
from app.transports import TransportFactory, create_http_client

logger = logging.getLogger("omniscrobble.mediabrowser_api")
MEDIABROWSER_SESSION_READ_TIMEOUT = 5.0


def _mediabrowser_items(response: httpx.Response, label: str) -> list[dict[str, Any]]:
    if response.status_code != 200:
        raise RuntimeError(f"{label} request failed with HTTP {response.status_code}.")
    body = response.json()
    if not isinstance(body, dict):
        raise RuntimeError(f"{label} response is malformed.")
    if "Items" not in body and body.get("TotalRecordCount") != 0:
        raise RuntimeError(f"{label} response is missing its item collection.")
    items = body.get("Items", [])
    if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
        raise RuntimeError(f"{label} item collection is malformed.")
    total = body.get("TotalRecordCount")
    if total is not None:
        try:
            count = int(total)
        except (TypeError, ValueError) as exc:
            raise RuntimeError(f"{label} total count is malformed.") from exc
        if count != len(items):
            raise RuntimeError(f"{label} snapshot is incomplete.")
    return items


class BaseMediaBrowserClient:
    """Asynchronous client for interacting with Jellyfin and Emby REST APIs."""

    def __init__(
        self,
        base_url: Optional[str] = None,
        token: Optional[str] = None,
        user_id: Optional[str] = None,
        client: Optional[httpx.AsyncClient] = None,
        server_type: str = "jellyfin",
        *,
        clock: Clock | None = None,
        transport_factory: TransportFactory | None = None,
    ):
        self._transport_factory = transport_factory
        self._clock = resolve_clock(clock)
        self.base_url = (base_url or "").rstrip("/")
        self.token = token or ""
        self.user_id = user_id or ""
        self.server_type = server_type.lower()
        self.product_name = "Jellyfin" if self.server_type == "jellyfin" else "Emby"
        self._external_client = client
        self._internal_client: Optional[httpx.AsyncClient] = None
        self._session_server_id: str | None = None
        self._session_connection: tuple[str, str] | None = None
        self._session_read_lock = asyncio.Lock()
        self._next_up_cache: list[dict[str, Any]] = []
        self._next_up_cache_ts: float = 0.0
        self._next_up_cache_ttl: float = 300.0

    @property
    def session_server_id(self) -> str | None:
        if (self.base_url, self.token) == self._session_connection:
            return self._session_server_id
        return None

    def is_configured(self) -> bool:
        """Returns True if the server URL and token/API key are configured."""
        return bool(self.base_url and self.token)

    def get_client(self) -> httpx.AsyncClient:
        if self._external_client is not None:
            return self._external_client
        if self._internal_client is None or self._internal_client.is_closed:
            self._internal_client = create_http_client(timeout=15.0, transport_factory=self._transport_factory)
        return self._internal_client

    async def close(self) -> None:
        if self._internal_client and not self._internal_client.is_closed:
            await self._internal_client.aclose()
            self._internal_client = None

    def _get_headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/json",
            f"X-{self.product_name}-Client-Identifier": "omniscrobble",
            f"X-{self.product_name}-Product": "Omniscrobble",
            f"X-{self.product_name}-Version": "1.5.0",
        }
        if self.token:
            headers["X-Emby-Token"] = self.token
            headers["Authorization"] = (
                'MediaBrowser Client="Omniscrobble", Device="Omniscrobble", '
                f'DeviceId="omniscrobble", Version="1.5.0", Token="{self.token}"'
            )
        return headers

    async def check_connection(self) -> dict[str, Any]:
        """Verify connectivity with the media server and return server details."""
        if not self.is_configured():
            return {"status": "unconfigured", "message": f"{self.product_name} URL or token not configured"}

        url = f"{self.base_url}/System/Info"
        client = self.get_client()
        try:
            resp = await client.get(url, headers=self._get_headers())
            if resp.status_code == 200:
                data = resp.json()
                return {
                    "status": "connected",
                    "server_name": data.get("ServerName", self.product_name),
                    "version": data.get("Version", ""),
                    "id": data.get("Id", ""),
                    "operating_system": data.get("OperatingSystem", ""),
                }
            elif resp.status_code in (401, 403):
                return {"status": "unauthorized", "message": f"Invalid {self.product_name} API key or token"}
            return {
                "status": "error",
                "status_code": resp.status_code,
                "message": f"{self.product_name} returned status {resp.status_code}",
            }
        except httpx.RequestError as exc:
            logger.warning("Failed to connect to %s at %s: %s", self.product_name, self.base_url, exc)
            return {"status": "unreachable", "message": str(exc)}

    async def get_default_user_id(self) -> Optional[str]:
        """Fetch or auto-detect primary user ID if not explicitly specified."""
        if self.user_id:
            return self.user_id
        if not self.is_configured():
            return None

        url = f"{self.base_url}/Users"
        client = self.get_client()
        try:
            resp = await client.get(url, headers=self._get_headers())
            if resp.status_code == 200:
                users = resp.json()
                if isinstance(users, list) and users:
                    # Prefer admin user or fallback to first user
                    admin = next(
                        (u for u in users if isinstance(u, dict) and u.get("Policy", {}).get("IsAdministrator")),
                        users[0],
                    )
                    uid = admin.get("Id") if isinstance(admin, dict) else None
                    if uid:
                        self.user_id = str(uid)
                        return self.user_id
        except httpx.RequestError as exc:
            logger.error("Failed to fetch users from %s: %s", self.product_name, exc)
        return None

    async def get_library_sections(self) -> list[dict[str, Any]]:
        """Return all movie and show library sections on the server."""
        if not self.is_configured():
            return []

        user_id = await self.get_default_user_id()
        client = self.get_client()
        try:
            if user_id:
                url = f"{self.base_url}/Users/{user_id}/Views"
            else:
                url = f"{self.base_url}/Library/MediaFolders"

            resp = await client.get(url, headers=self._get_headers())
            items = _mediabrowser_items(resp, f"{self.product_name} libraries")
            sections = []
            for item in items:
                c_type = str(item.get("CollectionType") or "").lower()
                sec_type = None
                if c_type in ("movies", "movie"):
                    sec_type = "movie"
                elif c_type in ("tvshows", "shows", "series"):
                    sec_type = "show"

                if sec_type:
                    sections.append(
                        {
                            "key": str(item.get("Id")),
                            "title": item.get("Name", ""),
                            "type": sec_type,
                        }
                    )
            return sections
        except httpx.RequestError as exc:
            logger.error("Network error fetching %s library sections: %s", self.product_name, exc)
            raise RuntimeError(f"{self.product_name} libraries could not be read completely.") from exc

    async def get_next_up(self, *, limit: int = 20, force_refresh: bool = False) -> list[dict[str, Any]]:
        """Return Next Up episodes (oldest unwatched available episode per active show)."""
        if not self.is_configured():
            return []

        now = self._clock()
        if not force_refresh and self._next_up_cache and (now - self._next_up_cache_ts < self._next_up_cache_ttl):
            return list(self._next_up_cache)

        user_id = await self.get_default_user_id()
        if not user_id:
            return []

        page_limit = max(1, min(int(limit), 50))
        url = f"{self.base_url}/Shows/NextUp"
        client = self.get_client()
        try:
            resp = await client.get(
                url,
                headers=self._get_headers(),
                params={"UserId": user_id, "Limit": page_limit, "Fields": "ProviderIds,DateCreated"},
            )
            if resp.status_code != 200:
                logger.warning("%s NextUp request returned HTTP %s", self.product_name, resp.status_code)
                return []
            body = resp.json()
            rows = body.get("Items", []) if isinstance(body, dict) else None
            if not isinstance(rows, list):
                return []
            items: list[dict[str, Any]] = []
            for row in rows:
                if not isinstance(row, dict):
                    continue
                show_title = str(row.get("SeriesName") or "").strip()
                season_raw = row.get("ParentIndexNumber")
                episode_raw = row.get("IndexNumber")
                if not show_title or season_raw is None or episode_raw is None:
                    continue
                try:
                    season = int(season_raw)
                    episode = int(episode_raw)
                except (TypeError, ValueError):
                    continue
                if season <= 0 or episode <= 0:
                    continue
                user_data = row.get("UserData")
                last_played = user_data.get("LastPlayedDate") if isinstance(user_data, dict) else None
                last_watched_at = str(last_played or row.get("DateCreated") or "").strip()
                provider_ids = row.get("ProviderIds")
                ids: dict[str, Any] = {}
                if isinstance(provider_ids, dict):
                    for src_key, dst_key in (("Imdb", "imdb"), ("Tmdb", "tmdb"), ("Tvdb", "tvdb")):
                        raw_val = provider_ids.get(src_key)
                        if raw_val is not None and str(raw_val).strip():
                            ids[dst_key] = str(raw_val).strip()
                items.append(
                    {
                        "show_title": show_title,
                        "season": season,
                        "episode": episode,
                        "episode_title": str(row.get("Name") or "").strip(),
                        "last_watched_at": last_watched_at,
                        "ids": ids,
                        "source": self.product_name.lower(),
                        "available": True,
                    }
                )
            self._next_up_cache = items
            self._next_up_cache_ts = now
            return list(items)
        except Exception as exc:
            logger.warning("%s NextUp fetch failed: %s", self.product_name, type(exc).__name__)
            return []

    async def get_active_sessions(self) -> tuple[str, list[dict[str, Any]]]:
        """Read the configured server's identity and raw /Sessions payload."""
        async with asyncio.timeout(MEDIABROWSER_SESSION_READ_TIMEOUT), self._session_read_lock:
            if not self.is_configured():
                raise ValueError(f"{self.product_name} connection is unconfigured")
            base_url = self.base_url
            connection = (base_url, self.token)
            headers = self._get_headers()
            client = self.get_client()
            server_id = self.session_server_id
            if server_id is None:
                response = await client.get(f"{base_url}/System/Info", headers=headers)
                response.raise_for_status()
                info = mapping(response.json())
                server_id = identifier(info.get("Id"))
                if not server_id:
                    raise ValueError(f"{self.product_name} server identity is missing")
            response = await client.get(f"{base_url}/Sessions", headers=headers)
            response.raise_for_status()
            rows = response.json()
            if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                raise ValueError(f"Invalid {self.product_name} sessions response")
            if (self.base_url, self.token) != connection:
                raise ValueError(f"{self.product_name} connection changed during session polling")
            self._session_connection, self._session_server_id = connection, server_id
        return server_id, rows

    async def get_movies(self, section_key: str) -> list[dict[str, Any]]:
        """Fetch all movies in a given library section."""
        if not self.is_configured():
            return []

        user_id = await self.get_default_user_id()
        client = self.get_client()
        endpoint = f"/Users/{user_id}/Items" if user_id else "/Items"
        url = f"{self.base_url}{endpoint}"
        params = {
            "ParentId": section_key,
            "IncludeItemTypes": "Movie",
            "Recursive": "true",
            "Fields": "ProviderIds,UserData,ProductionYear",
        }
        try:
            resp = await client.get(url, headers=self._get_headers(), params=params)
            container = _mediabrowser_items(resp, f"{self.product_name} movies in section {section_key}")
            movies = []
            for item in container:
                rating_key = str(item.get("Id", ""))
                title = item.get("Name", "")
                year = item.get("ProductionYear")
                provider_ids = item.get("ProviderIds") or {}
                ids = _extract_provider_ids(provider_ids, item)

                user_data = item.get("UserData") or {}
                is_watched = bool(user_data.get("Played", False))
                view_count = int(user_data.get("PlayCount", 1 if is_watched else 0))
                last_viewed_at = user_data.get("LastPlayedDate")
                user_rating = user_data.get("Rating") or user_data.get("UserRating")

                movies.append(
                    {
                        "rating_key": rating_key,
                        "title": title,
                        "year": year,
                        "ids": ids,
                        "view_count": view_count,
                        "is_watched": is_watched,
                        "last_viewed_at": last_viewed_at,
                        "duration_ms": item["RunTimeTicks"] // 10_000
                        if type(item.get("RunTimeTicks")) is int
                        else None,
                        "user_rating": user_rating,
                        "rating": user_rating,
                    }
                )
            return movies
        except httpx.RequestError as exc:
            logger.error("Network error fetching movies from %s: %s", self.product_name, exc)
            raise RuntimeError(
                f"{self.product_name} movies in section {section_key} could not be read completely."
            ) from exc

    async def get_episodes(self, section_key: str) -> list[dict[str, Any]]:
        """Fetch all episodes in a given show library section."""
        if not self.is_configured():
            return []

        user_id = await self.get_default_user_id()
        client = self.get_client()
        endpoint = f"/Users/{user_id}/Items" if user_id else "/Items"
        url = f"{self.base_url}{endpoint}"
        params = {
            "ParentId": section_key,
            "IncludeItemTypes": "Episode",
            "Recursive": "true",
            "Fields": "ProviderIds,UserData,SeriesName,IndexNumber,ParentIndexNumber,ProductionYear",
        }
        try:
            resp = await client.get(url, headers=self._get_headers(), params=params)
            container = _mediabrowser_items(resp, f"{self.product_name} episodes in section {section_key}")
            parent_ids = {
                str(item["SeriesId"])
                for item in container
                if item.get("SeriesId") and not item.get("SeriesProviderIds")
            }
            parents: dict[str, Any] = {}
            if parent_ids:
                try:
                    parent_response = await client.get(
                        url,
                        headers=self._get_headers(),
                        params={
                            "ParentId": section_key,
                            "IncludeItemTypes": "Series",
                            "Recursive": "true",
                            "Fields": "ProviderIds,ProductionYear",
                        },
                    )
                    parent_items = _mediabrowser_items(
                        parent_response, f"{self.product_name} series in section {section_key}"
                    )
                    parents = {str(row["Id"]): row for row in parent_items if str(row.get("Id")) in parent_ids}
                except httpx.RequestError:
                    raise RuntimeError(f"{self.product_name} series identities could not be read completely.")
            episodes = []
            for item in container:
                rating_key = str(item.get("Id", ""))
                series_title = item.get("SeriesName", "")
                series = parents.get(str(item.get("SeriesId")), {})
                season_index = item.get("ParentIndexNumber")
                episode_index = item.get("IndexNumber")
                episode_title = item.get("Name", "")
                year = item.get("ProductionYear")
                provider_ids = item.get("ProviderIds") or {}
                ids = _extract_provider_ids(provider_ids, item)

                user_data = item.get("UserData") or {}
                is_watched = bool(user_data.get("Played", False))
                view_count = int(user_data.get("PlayCount", 1 if is_watched else 0))
                last_viewed_at = user_data.get("LastPlayedDate")
                user_rating = user_data.get("Rating") or user_data.get("UserRating")

                episodes.append(
                    {
                        "rating_key": rating_key,
                        "series_title": series_title,
                        "series_year": item.get("SeriesProductionYear") or series.get("ProductionYear"),
                        "series_ids": _extract_provider_ids(
                            item.get("SeriesProviderIds") or series.get("ProviderIds") or {}, {}
                        ),
                        "season": season_index,
                        "episode": episode_index,
                        "title": episode_title,
                        "year": year,
                        "ids": ids,
                        "view_count": view_count,
                        "is_watched": is_watched,
                        "last_viewed_at": last_viewed_at,
                        "duration_ms": item["RunTimeTicks"] // 10_000
                        if type(item.get("RunTimeTicks")) is int
                        else None,
                        "user_rating": user_rating,
                        "rating": user_rating,
                    }
                )
            return episodes
        except httpx.RequestError as exc:
            logger.error("Network error fetching episodes from %s: %s", self.product_name, exc)
            raise RuntimeError(
                f"{self.product_name} episodes in section {section_key} could not be read completely."
            ) from exc

    async def mark_as_watched(self, rating_key: str) -> bool:
        """Mark an item as played directly on the server."""
        if not self.is_configured() or not rating_key:
            return False

        user_id = await self.get_default_user_id()
        if not user_id:
            logger.error("Cannot mark watched on %s: no user_id available", self.product_name)
            return False

        url = f"{self.base_url}/Users/{user_id}/PlayedItems/{rating_key}"
        client = self.get_client()
        try:
            require_media_send()
            resp = await client.post(url, headers=self._get_headers())
            return resp.status_code in (200, 204)
        except httpx.RequestError as exc:
            logger.error("Failed to mark item %s as watched on %s: %s", rating_key, self.product_name, exc)
            return False

    async def mark_as_unwatched(self, rating_key: str) -> bool:
        """Mark an item as unplayed directly on the server."""
        if not self.is_configured() or not rating_key:
            return False

        user_id = await self.get_default_user_id()
        if not user_id:
            logger.error("Cannot mark unwatched on %s: no user_id available", self.product_name)
            return False

        url = f"{self.base_url}/Users/{user_id}/PlayedItems/{rating_key}"
        client = self.get_client()
        try:
            resp = await client.delete(url, headers=self._get_headers())
            return resp.status_code in (200, 204)
        except httpx.RequestError as exc:
            logger.error("Failed to mark item %s as unwatched on %s: %s", rating_key, self.product_name, exc)
            return False

    async def set_user_rating(self, rating_key: str, rating_10: float) -> bool:
        """Set user rating on the server."""
        if not self.is_configured() or not rating_key:
            return False

        user_id = await self.get_default_user_id()
        if not user_id:
            logger.error("Cannot set rating on %s: no user_id available", self.product_name)
            return False

        url = f"{self.base_url}/Users/{user_id}/Items/{rating_key}/Rating"
        params = {"rating": str(round(float(rating_10), 1))}
        client = self.get_client()
        try:
            require_media_send()
            resp = await client.post(url, headers=self._get_headers(), params=params)
            if resp.status_code == 204:
                return True
            if resp.status_code == 200:
                body: Any = None
                if resp.content:
                    try:
                        body = resp.json()
                    except ValueError:
                        body = None
                persisted: Any = None
                if isinstance(body, dict):
                    raw_user_data = body.get("UserData")
                    user_data: dict[str, Any] = raw_user_data if isinstance(raw_user_data, dict) else {}
                    for container in (body, user_data):
                        for key in ("Rating", "UserRating"):
                            if container.get(key) is not None:
                                persisted = container.get(key)
                                break
                        if persisted is not None:
                            break
                if (
                    isinstance(persisted, (int, float))
                    and not isinstance(persisted, bool)
                    and math.isfinite(float(persisted))
                    and round(float(persisted)) == round(float(rating_10))
                ):
                    return True
                logger.warning(
                    "%s did not persist numeric user rating for item %s (API response lacked confirmed Rating)",
                    self.product_name,
                    rating_key,
                )
                return False
            return False
        except httpx.RequestError as exc:
            logger.error("Failed to set rating for item %s on %s: %s", rating_key, self.product_name, exc)
            return False

    async def find_item(self, media: Any) -> Optional[dict[str, Any]]:
        """Find an item on Jellyfin/Emby matching media title, year, season, episode, and/or IDs."""
        if not self.is_configured():
            return None

        user_id = await self.get_default_user_id()
        endpoint = f"/Users/{user_id}/Items" if user_id else "/Items"
        url = f"{self.base_url}{endpoint}"
        client = self.get_client()

        media_type = getattr(media, "media_type", "movie")
        is_episode = media_type == "episode"
        item_type = "Episode" if is_episode else "Movie"
        search_title = getattr(media, "title", "")
        if is_episode:
            search_title = (
                getattr(media, "show_title", None) or getattr(media, "grandparent_title", None) or search_title
            )

        params = {
            "SearchTerm": search_title,
            "IncludeItemTypes": item_type,
            "Recursive": "true",
            "Fields": "ProviderIds,UserData,SeriesName,IndexNumber,ParentIndexNumber,ProductionYear",
        }
        try:
            resp = await client.get(url, headers=self._get_headers(), params=params)
            items = []
            if resp.status_code == 200:
                items = resp.json().get("Items", [])

            # Fallback for episode if direct search yielded no items: search Series first
            if is_episode and not items:
                series_resp = await client.get(
                    url,
                    headers=self._get_headers(),
                    params={"SearchTerm": search_title, "IncludeItemTypes": "Series", "Recursive": "true"},
                )
                if series_resp.status_code == 200:
                    series_index: IdentityIndex[dict[str, Any]] = IdentityIndex()
                    for series in series_resp.json().get("Items", []):
                        identity = match_identity(
                            "show", series.get("ProviderIds"), series.get("Name"), series.get("ProductionYear")
                        )
                        series_index.add(identity, series)
                    target_series = match_identity("show", {}, search_title, getattr(media, "show_year", None))
                    matched_series = series_index.match(target_series).value
                    if matched_series and matched_series.get("Id"):
                        s_id = matched_series["Id"]
                        ep_resp = await client.get(
                            url,
                            headers=self._get_headers(),
                            params={
                                "ParentId": s_id,
                                "IncludeItemTypes": "Episode",
                                "Recursive": "true",
                                "ParentIndexNumber": getattr(media, "season", 1),
                                "IndexNumber": getattr(media, "episode", 1),
                                "Fields": (
                                    "ProviderIds,UserData,SeriesName,IndexNumber,ParentIndexNumber,ProductionYear"
                                ),
                            },
                        )
                        if ep_resp.status_code == 200:
                            items = ep_resp.json().get("Items", [])
                            for item in items:
                                item.setdefault("SeriesName", matched_series.get("Name"))
                                item.setdefault("SeriesProductionYear", matched_series.get("ProductionYear"))

            candidates = [
                {
                    "rating_key": item.get("Id"),
                    "title": item.get("Name"),
                    "ids": _extract_provider_ids(item.get("ProviderIds") or {}, item),
                    "type": item.get("Type"),
                    "kind": str(item.get("Type") or item_type).lower(),
                    "year": item.get("ProductionYear"),
                    "series_title": item.get("SeriesName"),
                    "series_year": item.get("SeriesProductionYear"),
                    "season": item.get("ParentIndexNumber"),
                    "episode": item.get("IndexNumber"),
                }
                for item in items
            ]
            match = find_unique_media(media, candidates)
            if match is not None:
                return {key: match[key] for key in ("rating_key", "title", "ids", "type")}
        except httpx.RequestError as exc:
            logger.error("Failed to search %s for item %s: %s", self.product_name, search_title, exc)
        return None

    async def register_webhook(self, webhook_url: str) -> dict[str, Any]:
        """Auto-register an Omniscrobble webhook destination in Jellyfin or Emby."""
        if not self.is_configured():
            return {
                "success": False,
                "server": self.server_type,
                "error": f"{self.product_name} server URL or token is not configured.",
            }

        target_url = (webhook_url or "").strip()
        if not target_url:
            return {"success": False, "server": self.server_type, "error": "Webhook URL cannot be empty."}

        client = self.get_client()

        if self.server_type == "emby":
            # Emby /Webhooks endpoint
            try:
                resp = await client.get(f"{self.base_url}/Webhooks", headers=self._get_headers())
                if resp.status_code == 200:
                    existing = resp.json()
                    if isinstance(existing, list):
                        for wh in existing:
                            if isinstance(wh, dict) and wh.get("Url") == target_url:
                                return {
                                    "success": True,
                                    "status": "already_registered",
                                    "server": "emby",
                                    "url": target_url,
                                    "message": "Webhook is already registered on Emby.",
                                }

                payload = {
                    "Url": target_url,
                    "Name": "Omniscrobble",
                    "Events": [
                        "playback.start",
                        "playback.pause",
                        "playback.unpause",
                        "playback.stop",
                        "playback.scrobble",
                        "item.rate",
                        "user.data.saved",
                    ],
                }
                reg_resp = await client.post(f"{self.base_url}/Webhooks", json=payload, headers=self._get_headers())
                if reg_resp.status_code in (200, 201, 204):
                    logger.info("Successfully registered webhook on Emby: %s", target_url)
                    return {
                        "success": True,
                        "status": "registered",
                        "server": "emby",
                        "url": target_url,
                        "message": "Successfully registered webhook destination on Emby!",
                    }
                return {
                    "success": False,
                    "server": "emby",
                    "error": f"Emby returned HTTP {reg_resp.status_code}: {reg_resp.text[:150]}",
                }
            except Exception as exc:
                logger.error("Failed to register webhook on Emby: %s", exc)
                return {"success": False, "server": "emby", "error": str(exc)}

        else:
            # Jellyfin Webhook Plugin
            try:
                plugins_resp = await client.get(f"{self.base_url}/Plugins", headers=self._get_headers())
                if plugins_resp.status_code != 200:
                    return {
                        "success": False,
                        "server": "jellyfin",
                        "error": f"Jellyfin returned HTTP {plugins_resp.status_code} when listing plugins",
                    }

                plugins = plugins_resp.json()
                webhook_plugin = None
                for p in plugins:
                    p_name = p.get("Name", "").lower()
                    p_id = p.get("Id", "")
                    if "webhook" in p_name or p_id == "a2b0c239-0d12-4e08-9844-3d9698d5c414":
                        webhook_plugin = p
                        break

                if not webhook_plugin:
                    return {
                        "success": False,
                        "server": "jellyfin",
                        "error": (
                            "Jellyfin Webhook plugin is not installed. "
                            "Please install it from Dashboard > Plugins > Catalog."
                        ),
                    }

                plugin_id = webhook_plugin.get("Id")
                config_url = f"{self.base_url}/Plugins/{plugin_id}/Configuration"
                cfg_resp = await client.get(config_url, headers=self._get_headers())
                if cfg_resp.status_code != 200:
                    return {
                        "success": False,
                        "server": "jellyfin",
                        "error": f"Could not retrieve Jellyfin Webhook configuration: HTTP {cfg_resp.status_code}",
                    }

                cfg = cfg_resp.json()
                webhooks = cfg.get("Webhooks", [])
                for wh in webhooks:
                    if wh.get("Url") == target_url:
                        return {
                            "success": True,
                            "status": "already_registered",
                            "server": "jellyfin",
                            "url": target_url,
                            "message": "Webhook is already registered in Jellyfin Webhook plugin.",
                        }

                new_wh = {
                    "Name": "Omniscrobble",
                    "Url": target_url,
                    "NotificationType": ["PlaybackStart", "PlaybackProgress", "PlaybackStop", "UserDataSaved"],
                }
                webhooks.append(new_wh)
                cfg["Webhooks"] = webhooks

                update_resp = await client.post(config_url, json=cfg, headers=self._get_headers())
                if update_resp.status_code in (200, 204):
                    logger.info("Successfully registered webhook on Jellyfin: %s", target_url)
                    return {
                        "success": True,
                        "status": "registered",
                        "server": "jellyfin",
                        "url": target_url,
                        "message": "Successfully registered webhook destination in Jellyfin Webhook plugin!",
                    }
                return {
                    "success": False,
                    "server": "jellyfin",
                    "error": f"Failed to save Jellyfin Webhook config: HTTP {update_resp.status_code}",
                }
            except Exception as exc:
                logger.error("Failed to register webhook on Jellyfin: %s", exc)
                return {"success": False, "server": "jellyfin", "error": str(exc)}
