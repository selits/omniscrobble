"""Plex Media Server REST API client for two-way library reconciliation and scrobbling."""

import asyncio
import logging
from collections import Counter
from datetime import datetime, timezone
from typing import Any, Optional

import httpx

from app.clocks import Clock, resolve_clock
from app.config import Config
from app.media_identity import find_unique_media, identifier, mapping, normalize_plex_rating_key
from app.plex_parser import (
    PlexItemState,
    PlexSessionObservation,
    parse_plex_ids,
    parse_plex_item_state,
    parse_plex_session,
)
from app.services.eligibility import require_media_send
from app.transports import TransportFactory, create_http_client

logger = logging.getLogger("omniscrobble.plex_api")
PLEX_PLAYBACK_READ_TIMEOUT = 5.0


def _plex_collection(response: httpx.Response, name: str, label: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    if response.status_code != 200:
        raise RuntimeError(f"Plex {label} request failed with HTTP {response.status_code}.")
    body = response.json()
    container = body.get("MediaContainer") if isinstance(body, dict) else None
    if not isinstance(container, dict):
        raise RuntimeError(f"Plex {label} response is malformed.")
    if name not in container and container.get("size") not in (0, "0"):
        raise RuntimeError(f"Plex {label} collection is missing.")
    rows = container.get(name, [])
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise RuntimeError(f"Plex {label} collection is malformed.")
    for field in ("size", "totalSize"):
        reported = container.get(field)
        if reported is None:
            continue
        try:
            count = int(reported)
        except (TypeError, ValueError) as exc:
            raise RuntimeError(f"Plex {label} count is malformed.") from exc
        if count != len(rows):
            raise RuntimeError(f"Plex {label} snapshot is incomplete.")
    return container, rows


class PlexApiClient:
    """Asynchronous client for interacting with the local Plex Media Server REST API."""

    def __init__(
        self,
        base_url: Optional[str] = None,
        token: Optional[str] = None,
        client: Optional[httpx.AsyncClient] = None,
        *,
        clock: Clock | None = None,
        transport_factory: TransportFactory | None = None,
    ):
        self._transport_factory = transport_factory
        self._clock = resolve_clock(clock)
        self.server_type = "plex"
        self.base_url = (base_url if base_url is not None else Config.PLEX_URL).rstrip("/")
        self.token = token if token is not None else Config.PLEX_TOKEN
        self._external_client = client
        self._internal_client: Optional[httpx.AsyncClient] = None
        self._playback_server_id: str | None = None
        self._playback_connection: tuple[str, str] | None = None
        self._playback_read_lock = asyncio.Lock()
        self.playback_parse_rejections: dict[str, int] = {}
        self.playback_raw_session_count: int = 0
        self._on_deck_cache: list[dict[str, Any]] = []
        self._on_deck_cache_ts: float = 0.0
        self._on_deck_cache_ttl: float = 300.0

    def is_configured(self) -> bool:
        """Returns True if the Plex server URL and token are configured."""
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
            "X-Plex-Client-Identifier": "omniscrobble",
            "X-Plex-Product": "Omniscrobble",
            "X-Plex-Version": "1.5.0",
        }
        if self.token:
            headers["X-Plex-Token"] = self.token
        return headers

    async def check_connection(self) -> dict[str, Any]:
        """Verify connectivity with the Plex server and return basic server details."""
        if not self.is_configured():
            return {"status": "unconfigured", "message": "Plex URL or token not configured"}

        url = f"{self.base_url}/identity"
        client = self.get_client()
        try:
            resp = await client.get(url, headers=self._get_headers())
            if resp.status_code == 200:
                data = resp.json().get("MediaContainer", {})
                return {
                    "status": "connected",
                    "machine_identifier": data.get("machineIdentifier", ""),
                    "version": data.get("version", ""),
                }
            return {
                "status": "error",
                "status_code": resp.status_code,
                "message": f"Plex returned status {resp.status_code}",
            }
        except httpx.RequestError as exc:
            logger.warning("Failed to connect to Plex at %s: %s", self.base_url, exc)
            return {"status": "unreachable", "message": str(exc)}

    @property
    def playback_server_id(self) -> str | None:
        """Return the identity verified for the current playback connection."""
        if self._playback_connection != (self.base_url, self.token):
            return None
        return self._playback_server_id

    async def get_raw_playback_sessions(self) -> tuple[str, list[dict[str, Any]]]:
        """Read the configured server's identity and raw /status/sessions metadata rows."""
        async with asyncio.timeout(PLEX_PLAYBACK_READ_TIMEOUT), self._playback_read_lock:
            if not self.is_configured():
                raise ValueError("Plex playback connection is unconfigured")
            base_url = self.base_url
            connection = (base_url, self.token)
            headers = self._get_headers()
            client = self.get_client()
            server_id = self.playback_server_id
            if server_id is None:
                response = await client.get(f"{base_url}/identity", headers=headers)
                response.raise_for_status()
                container = mapping(mapping(response.json()).get("MediaContainer"))
                server_id = identifier(container.get("machineIdentifier"))
                if not server_id:
                    raise ValueError("Plex identity is missing")
            response = await client.get(f"{base_url}/status/sessions", headers=headers)
            response.raise_for_status()
            container = mapping(mapping(response.json()).get("MediaContainer"))
            rows = container.get("Metadata", [] if container.get("size") in (0, "0") else None)
            if not isinstance(rows, list):
                raise ValueError("Invalid Plex sessions response")
            if (self.base_url, self.token) != connection:
                raise ValueError("Plex connection changed during session polling")
            self._playback_connection, self._playback_server_id = connection, server_id
        return server_id, rows

    async def get_playback_sessions(self) -> tuple[str, list[PlexSessionObservation]]:
        """Read the configured server's current sessions under one request deadline."""
        server_id, rows = await self.get_raw_playback_sessions()
        rejected_rows: Counter[str] = Counter()
        observations = [
            session for row in rows if (session := parse_plex_session(row, rejected_rows=rejected_rows)) is not None
        ]
        self.playback_parse_rejections = dict(rejected_rows)
        self.playback_raw_session_count = len(rows)
        return server_id, observations

    async def get_item_playback_state(self, rating_key: str) -> tuple[str, PlexItemState | None]:
        """Read one Plex library item's current playback offset and watched metadata."""
        normalized_key = normalize_plex_rating_key(rating_key)
        if not normalized_key:
            raise ValueError("Plex item ratingKey is missing")
        async with asyncio.timeout(PLEX_PLAYBACK_READ_TIMEOUT), self._playback_read_lock:
            if not self.is_configured():
                raise ValueError("Plex playback connection is unconfigured")
            base_url = self.base_url
            connection = (base_url, self.token)
            headers = self._get_headers()
            client = self.get_client()
            server_id = self.playback_server_id
            if server_id is None:
                response = await client.get(f"{base_url}/identity", headers=headers)
                response.raise_for_status()
                container = mapping(mapping(response.json()).get("MediaContainer"))
                server_id = identifier(container.get("machineIdentifier"))
                if not server_id:
                    raise ValueError("Plex identity is missing")
            response = await client.get(f"{base_url}/library/metadata/{normalized_key}", headers=headers)
            response.raise_for_status()
            container = mapping(mapping(response.json()).get("MediaContainer"))
            rows = container.get("Metadata", [] if container.get("size") in (0, "0") else None)
            if not isinstance(rows, list):
                raise ValueError("Invalid Plex metadata response")
            if (self.base_url, self.token) != connection:
                raise ValueError("Plex connection changed during item lookup")
            self._playback_connection, self._playback_server_id = connection, server_id
        state = parse_plex_item_state(rows[0]) if rows else None
        return server_id, state

    async def get_item_metadata(self, rating_key: str) -> tuple[str, dict[str, Any] | None]:
        """Read canonical metadata and external IDs for one Plex library item."""
        normalized_key = normalize_plex_rating_key(rating_key)
        if not normalized_key:
            raise ValueError("Plex item ratingKey is missing")
        async with asyncio.timeout(PLEX_PLAYBACK_READ_TIMEOUT), self._playback_read_lock:
            if not self.is_configured():
                raise ValueError("Plex playback connection is unconfigured")
            base_url = self.base_url
            connection = (base_url, self.token)
            headers = self._get_headers()
            client = self.get_client()
            server_id = self.playback_server_id
            if server_id is None:
                response = await client.get(f"{base_url}/identity", headers=headers)
                response.raise_for_status()
                container = mapping(mapping(response.json()).get("MediaContainer"))
                server_id = identifier(container.get("machineIdentifier"))
                if not server_id:
                    raise ValueError("Plex identity is missing")
            response = await client.get(f"{base_url}/library/metadata/{normalized_key}", headers=headers)
            response.raise_for_status()
            container = mapping(mapping(response.json()).get("MediaContainer"))
            rows = container.get("Metadata", [] if container.get("size") in (0, "0") else None)
            if not isinstance(rows, list):
                raise ValueError("Invalid Plex metadata response")
            if (self.base_url, self.token) != connection:
                raise ValueError("Plex connection changed during item lookup")
            self._playback_connection, self._playback_server_id = connection, server_id
        if not rows or not isinstance(rows[0], dict):
            return server_id, None
        item = rows[0]
        raw_type = str(item.get("type") or "").strip().lower()
        raw_guids = item.get("Guid")
        guid_list: list[dict[str, str]] = raw_guids if isinstance(raw_guids, list) else []
        legacy_guid = str(item.get("guid") or "")
        ids = parse_plex_ids(guid_list, "") or parse_plex_ids([], legacy_guid)
        year_val = item.get("year")
        parsed_year = int(year_val) if isinstance(year_val, int) and not isinstance(year_val, bool) else None
        result: dict[str, Any] = {
            "rating_key": normalize_plex_rating_key(item.get("ratingKey")) or normalized_key,
            "media_type": raw_type,
            "title": str(item.get("title") or "").strip() or None,
            "year": parsed_year,
            "ids": ids,
        }
        if raw_type == "episode":
            show_year_raw = item.get("grandparentYear")
            show_year = (
                int(show_year_raw) if isinstance(show_year_raw, int) and not isinstance(show_year_raw, bool) else None
            )
            season_raw = item.get("parentIndex")
            episode_raw = item.get("index")
            result["show_title"] = str(item.get("grandparentTitle") or "").strip() or None
            result["show_year"] = show_year
            result["season"] = (
                int(season_raw) if isinstance(season_raw, int) and not isinstance(season_raw, bool) else None
            )
            result["episode"] = (
                int(episode_raw) if isinstance(episode_raw, int) and not isinstance(episode_raw, bool) else None
            )
            show_rk = normalize_plex_rating_key(item.get("grandparentRatingKey"))
            if show_rk:
                result["show_rating_key"] = show_rk
        return server_id, result

    async def get_library_sections(self) -> list[dict[str, Any]]:
        """Return all movie and show library sections on the Plex server."""
        if not self.is_configured():
            return []

        url = f"{self.base_url}/library/sections"
        client = self.get_client()
        try:
            resp = await client.get(url, headers=self._get_headers())
            _, directories = _plex_collection(resp, "Directory", "library sections")
            sections = []
            for sec in directories:
                sec_type = sec.get("type")
                if sec_type in ("movie", "show"):
                    sections.append(
                        {
                            "key": str(sec.get("key")),
                            "title": sec.get("title", ""),
                            "type": sec_type,
                            "uuid": sec.get("uuid", ""),
                        }
                    )
            return sections
        except httpx.RequestError as exc:
            logger.error("Network error fetching library sections: %s", exc)
            raise RuntimeError("Plex library sections could not be read completely.") from exc

    async def get_on_deck(self, *, limit: int = 20, force_refresh: bool = False) -> list[dict[str, Any]]:
        """Return Plex On Deck episodes (oldest unwatched available episode per active show)."""
        if not self.is_configured():
            return []

        now = self._clock()
        if not force_refresh and self._on_deck_cache and (now - self._on_deck_cache_ts < self._on_deck_cache_ttl):
            return list(self._on_deck_cache)

        container_size = max(1, min(int(limit), 50))
        url = f"{self.base_url}/library/onDeck"
        client = self.get_client()
        try:
            resp = await client.get(
                url,
                headers=self._get_headers(),
                params={"X-Plex-Container-Start": 0, "X-Plex-Container-Size": container_size},
            )
            if resp.status_code != 200:
                logger.warning("Plex On Deck request returned HTTP %s", resp.status_code)
                return []
            body = resp.json()
            container = body.get("MediaContainer") if isinstance(body, dict) else None
            rows = container.get("Metadata", []) if isinstance(container, dict) else None
            if not isinstance(rows, list):
                return []
            items: list[dict[str, Any]] = []
            for row in rows:
                if not isinstance(row, dict):
                    continue
                if str(row.get("type") or "").strip().lower() != "episode":
                    continue
                show_title = str(row.get("grandparentTitle") or "").strip()
                season_raw = row.get("parentIndex")
                episode_raw = row.get("index")
                if not show_title or season_raw is None or episode_raw is None:
                    continue
                try:
                    season = int(season_raw)
                    episode = int(episode_raw)
                except (TypeError, ValueError):
                    continue
                if season <= 0 or episode <= 0:
                    continue
                ts_raw = row.get("lastViewedAt") or row.get("addedAt")
                last_watched_at = ""
                if isinstance(ts_raw, (int, float)) and not isinstance(ts_raw, bool) and ts_raw > 0:
                    last_watched_at = datetime.fromtimestamp(float(ts_raw), timezone.utc).isoformat()
                guids_raw = row.get("Guid")
                ids: dict[str, Any] = {}
                if isinstance(guids_raw, list):
                    for guid in guids_raw:
                        if not isinstance(guid, dict):
                            continue
                        guid_str = str(guid.get("id") or "")
                        if "://" not in guid_str:
                            continue
                        scheme, value = guid_str.split("://", 1)
                        scheme_l = scheme.strip().lower()
                        value_s = value.strip()
                        if scheme_l in {"imdb", "tmdb", "tvdb"} and value_s:
                            ids[scheme_l] = value_s
                items.append(
                    {
                        "show_title": show_title,
                        "season": season,
                        "episode": episode,
                        "episode_title": str(row.get("title") or "").strip(),
                        "last_watched_at": last_watched_at,
                        "ids": ids,
                        "source": "plex",
                        "available": True,
                    }
                )
            self._on_deck_cache = items
            self._on_deck_cache_ts = now
            return list(items)
        except Exception as exc:
            logger.warning("Plex On Deck fetch failed: %s", type(exc).__name__)
            return []

    async def get_movies(self, section_key: str) -> list[dict[str, Any]]:
        """Fetch all movies in a given library section."""
        if not self.is_configured():
            return []

        url = f"{self.base_url}/library/sections/{section_key}/all?type=1"
        client = self.get_client()
        try:
            resp = await client.get(url, headers=self._get_headers())
            _, metadata_list = _plex_collection(resp, "Metadata", f"movies in section {section_key}")
            movies = []
            for item in metadata_list:
                rating_key = str(item.get("ratingKey", ""))
                title = item.get("title", "")
                year = item.get("year")
                guid_list = item.get("Guid", [])
                legacy_guid = item.get("guid", "")
                ids = parse_plex_ids(guid_list, legacy_guid)

                view_count = int(item.get("viewCount", 0))
                last_viewed_at = item.get("lastViewedAt")
                user_rating = item.get("userRating")

                movies.append(
                    {
                        "rating_key": rating_key,
                        "title": title,
                        "year": year,
                        "ids": ids,
                        "guid": legacy_guid,
                        "view_count": view_count,
                        "is_watched": view_count > 0,
                        "last_viewed_at": last_viewed_at,
                        "duration_ms": item.get("duration"),
                        "user_rating": user_rating,
                    }
                )
            return movies
        except httpx.RequestError as exc:
            logger.error("Network error fetching movies from section %s: %s", section_key, exc)
            raise RuntimeError(f"Plex movies in section {section_key} could not be read completely.") from exc

    async def get_episodes(self, section_key: str) -> list[dict[str, Any]]:
        """Fetch all episodes across all TV shows in a given show library section."""
        if not self.is_configured():
            return []

        url = f"{self.base_url}/library/sections/{section_key}/all?type=4"
        client = self.get_client()
        try:
            resp = await client.get(url, headers=self._get_headers())
            _, metadata_list = _plex_collection(resp, "Metadata", f"episodes in section {section_key}")
            parent_ids = {
                str(item["grandparentRatingKey"])
                for item in metadata_list
                if item.get("grandparentRatingKey") and not parse_plex_ids([], item.get("grandparentGuid") or "")
            }
            parents: dict[str, Any] = {}
            if parent_ids:
                try:
                    parent_response = await client.get(
                        f"{self.base_url}/library/sections/{section_key}/all?type=2", headers=self._get_headers()
                    )
                    _, parent_rows = _plex_collection(parent_response, "Metadata", f"series in section {section_key}")
                    parents = {
                        str(row["ratingKey"]): row for row in parent_rows if str(row.get("ratingKey")) in parent_ids
                    }
                except httpx.RequestError:
                    raise RuntimeError("Plex series identities could not be read completely.")
            episodes = []
            for item in metadata_list:
                rating_key = str(item.get("ratingKey", ""))
                grandparent_title = item.get("grandparentTitle", "")
                grandparent_rating_key = str(item.get("grandparentRatingKey", ""))
                series = parents.get(grandparent_rating_key, {})
                season_index = item.get("parentIndex")
                episode_index = item.get("index")
                episode_title = item.get("title", "")
                year = item.get("year")
                guid_list = item.get("Guid", [])
                legacy_guid = item.get("guid", "")
                ids = parse_plex_ids(guid_list, legacy_guid)

                view_count = int(item.get("viewCount", 0))
                last_viewed_at = item.get("lastViewedAt")
                user_rating = item.get("userRating")

                episodes.append(
                    {
                        "rating_key": rating_key,
                        "series_title": grandparent_title,
                        "series_year": item.get("grandparentYear") or series.get("year"),
                        "series_ids": parse_plex_ids(
                            series.get("Guid", []), series.get("guid") or item.get("grandparentGuid") or ""
                        ),
                        "grandparent_rating_key": grandparent_rating_key,
                        "season": season_index,
                        "episode": episode_index,
                        "title": episode_title,
                        "year": year,
                        "ids": ids,
                        "guid": legacy_guid,
                        "view_count": view_count,
                        "is_watched": view_count > 0,
                        "last_viewed_at": last_viewed_at,
                        "duration_ms": item.get("duration"),
                        "user_rating": user_rating,
                    }
                )
            return episodes
        except httpx.RequestError as exc:
            logger.error("Network error fetching episodes from section %s: %s", section_key, exc)
            raise RuntimeError(f"Plex episodes in section {section_key} could not be read completely.") from exc

    async def get_shows(self, section_key: str) -> list[dict[str, Any]]:
        """Fetch TV shows from a Plex library section including external IDs and labels."""
        if not self.is_configured():
            return []
        url = f"{self.base_url}/library/sections/{section_key}/all"
        params = {"type": "2", "includeGuids": "1"}
        client = self.get_client()
        try:
            resp = await client.get(url, headers=self._get_headers(), params=params)
            if resp.status_code != 200:
                logger.warning("Failed to fetch shows from Plex section %s: HTTP %s", section_key, resp.status_code)
                raise RuntimeError(f"Plex shows in section {section_key} could not be read completely.")
            _, items = _plex_collection(resp, "Metadata", f"Plex shows in section {section_key}")
            shows: list[dict[str, Any]] = []
            for item in items:
                raw_labels = item.get("Label") or []
                labels = [
                    str(lbl.get("tag")).strip()
                    for lbl in raw_labels
                    if isinstance(lbl, dict) and str(lbl.get("tag") or "").strip()
                ]
                shows.append(
                    {
                        "rating_key": str(item.get("ratingKey", "")),
                        "section_key": str(section_key),
                        "title": str(item.get("title") or "").strip(),
                        "year": item.get("year"),
                        "ids": parse_plex_ids(item.get("Guid", []), item.get("guid", "")),
                        "labels": labels,
                    }
                )
            return shows
        except httpx.RequestError as exc:
            logger.error("Network error fetching shows from section %s: %s", section_key, exc)
            raise RuntimeError(f"Plex shows in section {section_key} could not be read completely.") from exc

    async def update_show_labels(
        self,
        section_key: str,
        rating_key: str,
        labels: list[str],
        *,
        removed_labels: list[str] | None = None,
    ) -> bool:
        """Replace a Plex show's labels with the provided list, preserving all other caller-kept labels."""
        if not self.is_configured() or not section_key or not rating_key:
            return False
        cleaned = list(dict.fromkeys(str(lbl).strip() for lbl in labels if str(lbl).strip()))
        url = f"{self.base_url}/library/sections/{section_key}/all"
        params: dict[str, str] = {"type": "2", "id": str(rating_key)}
        if cleaned:
            params["label.locked"] = "1"
            for idx, tag in enumerate(cleaned):
                params[f"label[{idx}].tag.tag"] = tag
        else:
            params["label.locked"] = "0"
            to_remove = [str(lbl).strip() for lbl in (removed_labels or []) if str(lbl).strip()]
            params["label[].tag.tag-"] = ",".join(to_remove) if to_remove else ""
        client = self.get_client()
        try:
            resp = await client.put(url, headers=self._get_headers(), params=params)
            if resp.status_code not in (200, 204):
                logger.warning(
                    "Failed to update labels for Plex show %s in section %s: HTTP %s",
                    rating_key,
                    section_key,
                    resp.status_code,
                )
                return False
            return True
        except httpx.RequestError as exc:
            logger.error("Network error updating labels for Plex show %s: %s", rating_key, exc)
            return False

    async def mark_as_watched(self, rating_key: str) -> bool:
        """Mark an item as watched (scrobble) directly on the Plex server."""
        if not self.is_configured() or not rating_key:
            return False

        url = f"{self.base_url}/:/scrobble"
        params = {"key": rating_key, "identifier": "com.plexapp.plugins.library"}
        client = self.get_client()
        try:
            require_media_send()
            resp = await client.get(url, headers=self._get_headers(), params=params)
            return resp.status_code == 200
        except httpx.RequestError as exc:
            logger.error("Failed to mark rating_key %s as watched: %s", rating_key, exc)
            return False

    async def mark_as_unwatched(self, rating_key: str) -> bool:
        """Mark an item as unwatched (unscrobble) directly on the Plex server."""
        if not self.is_configured() or not rating_key:
            return False

        url = f"{self.base_url}/:/unscrobble"
        params = {"key": rating_key, "identifier": "com.plexapp.plugins.library"}
        client = self.get_client()
        try:
            resp = await client.get(url, headers=self._get_headers(), params=params)
            return resp.status_code == 200
        except httpx.RequestError as exc:
            logger.error("Failed to mark rating_key %s as unwatched: %s", rating_key, exc)
            return False

    async def set_user_rating(self, rating_key: str, rating_10: float) -> bool:
        """Set user rating (0-10 scale) on the Plex server."""
        if not self.is_configured() or not rating_key:
            return False

        url = f"{self.base_url}/:/rate"
        params = {
            "key": rating_key,
            "identifier": "com.plexapp.plugins.library",
            "rating": str(round(float(rating_10), 1)),
        }
        client = self.get_client()
        try:
            require_media_send()
            resp = await client.get(url, headers=self._get_headers(), params=params)
            return resp.status_code == 200
        except httpx.RequestError as exc:
            logger.error("Failed to set rating for rating_key %s: %s", rating_key, exc)
            return False

    async def find_item(self, media: Any) -> Optional[dict[str, Any]]:
        """Find an item on Plex matching media title, year, season, episode, and/or IDs."""
        if not self.is_configured():
            return None

        client = self.get_client()
        media_type = getattr(media, "media_type", "movie")
        is_episode = media_type == "episode"
        search_title = getattr(media, "title", "")
        if is_episode:
            search_title = (
                getattr(media, "show_title", None) or getattr(media, "grandparent_title", None) or search_title
            )

        url = f"{self.base_url}/search"
        params = {"query": search_title}
        try:
            resp = await client.get(url, headers=self._get_headers(), params=params)
            if resp.status_code != 200:
                return None

            container = resp.json().get("MediaContainer", {})
            metadata_list = container.get("Metadata", [])
            candidates = [
                {
                    "rating_key": item.get("ratingKey"),
                    "title": item.get("title"),
                    "ids": parse_plex_ids(item.get("Guid", []), item.get("guid", "")),
                    "type": item.get("type"),
                    "kind": item.get("type") or media_type,
                    "year": item.get("year"),
                    "series_title": item.get("grandparentTitle"),
                    "series_year": item.get("grandparentYear"),
                    "season": item.get("parentIndex"),
                    "episode": item.get("index"),
                }
                for item in metadata_list
            ]
            match = find_unique_media(media, candidates)
            if match is not None:
                return {key: match[key] for key in ("rating_key", "title", "ids", "type")}
        except httpx.RequestError as exc:
            logger.error("Failed to search Plex for item %s: %s", search_title, exc)
        return None

    async def get_webhooks(self) -> list[str]:
        """Fetch currently registered webhook URLs from plex.tv account API."""
        if not self.token:
            return []

        url = "https://plex.tv/api/v2/user/webhooks"
        headers = {
            "Accept": "application/json",
            "X-Plex-Token": self.token,
            "X-Plex-Client-Identifier": "omniscrobble",
            "X-Plex-Product": "Omniscrobble",
        }
        client = self.get_client()
        try:
            resp = await client.get(url, headers=headers)
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, list):
                    return [w if isinstance(w, str) else w.get("url", "") for w in data]
            return []
        except Exception as exc:
            logger.warning("Failed to fetch Plex webhooks: %s", exc)
            return []

    async def register_webhook(self, webhook_url: str) -> dict[str, Any]:
        """Auto-register an Omniscrobble webhook destination in Plex via plex.tv."""
        if not self.token:
            return {"success": False, "server": "plex", "error": "Plex token is required for webhook registration."}

        target_url = (webhook_url or "").strip()
        if not target_url:
            return {"success": False, "server": "plex", "error": "Webhook URL cannot be empty."}

        client = self.get_client()
        headers = {
            "Accept": "application/json",
            "X-Plex-Token": self.token,
            "X-Plex-Client-Identifier": "omniscrobble",
            "X-Plex-Product": "Omniscrobble",
        }

        # Check existing webhooks to avoid duplicates
        existing = await self.get_webhooks()
        if target_url in existing:
            return {
                "success": True,
                "status": "already_registered",
                "server": "plex",
                "url": target_url,
                "message": "Webhook is already registered on Plex account.",
            }

        url = "https://plex.tv/api/v2/user/webhooks"
        try:
            resp = await client.post(url, headers=headers, params={"url": target_url}, json={"url": target_url})
            if resp.status_code in (200, 201):
                logger.info("Successfully registered webhook on Plex: %s", target_url)
                return {
                    "success": True,
                    "status": "registered",
                    "server": "plex",
                    "url": target_url,
                    "message": "Successfully registered webhook destination on Plex!",
                }
            elif resp.status_code == 403:
                return {
                    "success": False,
                    "server": "plex",
                    "error": "Plex Pass is required by Plex to configure webhook destinations.",
                }
            return {
                "success": False,
                "server": "plex",
                "error": f"Plex returned HTTP {resp.status_code}: {resp.text[:150]}",
            }
        except Exception as exc:
            logger.error("Failed to register webhook on Plex: %s", exc)
            return {"success": False, "server": "plex", "error": str(exc)}
