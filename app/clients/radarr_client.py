"""Client for interacting with Radarr API."""

from __future__ import annotations

import logging
from typing import Any, Optional

import httpx

from app.clients.sonarr_client import parse_radarr_webhook as parse_radarr_webhook
from app.clocks import Clock, resolve_clock
from app.config import Config
from app.transports import TransportFactory, create_http_client

logger = logging.getLogger("radarr_client")


class RadarrClient:
    """Asynchronous client for Radarr v3/v4 REST API."""

    def __init__(
        self,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        client: Optional[httpx.AsyncClient] = None,
        *,
        config: type[Config] = Config,
        clock: Clock | None = None,
        transport_factory: TransportFactory | None = None,
    ):
        self._transport_factory = transport_factory
        self._clock = resolve_clock(clock)
        self.config = config
        self.base_url = (base_url if base_url is not None else self.config.RADARR_URL).rstrip("/")
        self.api_key = api_key if api_key is not None else self.config.RADARR_API_KEY
        self._external_client = client
        self._internal_client: Optional[httpx.AsyncClient] = None
        self._cached_movies: list[dict[str, Any]] = []
        self._cache_timestamp: float = 0.0
        self._cache_ttl: float = 300.0  # 5 minutes in-memory cache
        self._cached_calendar: list[dict[str, Any]] = []
        self._calendar_cache_key: tuple[str, str] | None = None
        self._calendar_cache_timestamp: float = 0.0

    @property
    def is_configured(self) -> bool:
        return bool(self.base_url and self.api_key)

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
        return {
            "X-Api-Key": self.api_key,
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

    async def check_connection(self) -> dict[str, Any]:
        """Verify connectivity with Radarr and return system status details."""
        if not self.is_configured:
            return {"status": "unconfigured", "message": "Radarr URL or API key not configured"}

        url = f"{self.base_url}/api/v3/system/status"
        client = self.get_client()
        try:
            resp = await client.get(url, headers=self._get_headers())
            if resp.status_code == 200:
                data = resp.json()
                return {
                    "status": "connected",
                    "app_name": data.get("appName", "Radarr"),
                    "version": data.get("version", "unknown"),
                }
            return {"status": "error", "message": f"Radarr HTTP {resp.status_code}"}
        except Exception as e:
            return {"status": "error", "message": str(e)}

    async def get_movies(
        self,
        client: Optional[httpx.AsyncClient] = None,
        force_refresh: bool = False,
        *,
        raise_on_error: bool = False,
    ) -> list[dict[str, Any]]:
        """Fetch all movies from Radarr, using an in-memory cache."""
        if not self.is_configured:
            if raise_on_error:
                raise RuntimeError("Radarr is not configured.")
            return []

        now = self._clock()
        if not force_refresh and self._cached_movies and (now - self._cache_timestamp < self._cache_ttl):
            return self._cached_movies

        url = f"{self.base_url}/api/v3/movie"
        active_client = client or self.get_client()

        try:
            resp = await active_client.get(url, headers=self._get_headers())
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, list):
                    simplified = [
                        {
                            "id": m.get("id"),
                            "title": m.get("title", ""),
                            "year": m.get("year"),
                            "tmdbId": m.get("tmdbId"),
                            "imdbId": m.get("imdbId"),
                            "status": m.get("status", ""),
                            "monitored": m.get("monitored", True),
                            "hasFile": m.get("hasFile", False),
                            "tags": list(m.get("tags") or []),
                        }
                        for m in data
                        if m.get("title")
                    ]
                    # Sort alphabetically
                    simplified.sort(key=lambda x: x["title"].lower())
                    self._cached_movies = simplified
                    self._cache_timestamp = now
                    return self._cached_movies
                if raise_on_error:
                    raise RuntimeError("Radarr movies response was not a list.")
            else:
                logger.warning(f"Radarr API returned status {resp.status_code}: {resp.text[:200]}")
                if raise_on_error:
                    raise RuntimeError(f"Radarr returned HTTP {resp.status_code}.")
        except RuntimeError:
            raise
        except Exception as e:
            logger.error(f"Failed to fetch movies from Radarr ({url}): {e}")
            if raise_on_error:
                raise RuntimeError(f"Failed to fetch movies from Radarr: {e}") from e

        return self._cached_movies

    async def get_tags(
        self,
        client: Optional[httpx.AsyncClient] = None,
        *,
        raise_on_error: bool = False,
    ) -> list[dict[str, Any]]:
        """Fetch configured tags from Radarr."""
        if not self.is_configured:
            if raise_on_error:
                raise RuntimeError("Radarr is not configured.")
            return []
        url = f"{self.base_url}/api/v3/tag"
        active_client = client or self.get_client()
        try:
            resp = await active_client.get(url, headers=self._get_headers())
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, list):
                    return [
                        {"id": int(t["id"]), "label": str(t.get("label") or "")}
                        for t in data
                        if isinstance(t, dict) and t.get("id") is not None
                    ]
                if raise_on_error:
                    raise RuntimeError("Radarr tags response was not a list.")
            elif raise_on_error:
                raise RuntimeError(f"Radarr tags returned HTTP {resp.status_code}.")
        except RuntimeError:
            raise
        except Exception as e:
            logger.warning(f"Failed to fetch tags from Radarr ({url}): {e}")
            if raise_on_error:
                raise RuntimeError(f"Failed to fetch tags from Radarr: {e}") from e
        return []

    async def get_calendar(
        self,
        start: str,
        end: str,
        *,
        client: Optional[httpx.AsyncClient] = None,
        force_refresh: bool = False,
    ) -> list[dict[str, Any]]:
        """Fetch upcoming movies from Radarr calendar API with short in-memory caching."""
        if not self.is_configured:
            return []

        key = (str(start), str(end))
        now = self._clock()
        if (
            not force_refresh
            and self._calendar_cache_key == key
            and self._cached_calendar
            and (now - self._calendar_cache_timestamp < self._cache_ttl)
        ):
            return list(self._cached_calendar)

        url = f"{self.base_url}/api/v3/calendar"
        active_client = client or self.get_client()
        try:
            resp = await active_client.get(
                url,
                params={"start": key[0], "end": key[1]},
                headers=self._get_headers(),
            )
            if resp.status_code != 200:
                logger.warning("Radarr calendar request returned HTTP %s", resp.status_code)
                return []
            data = resp.json()
            if not isinstance(data, list):
                return []
            items: list[dict[str, Any]] = []
            for entry in data:
                if not isinstance(entry, dict):
                    continue
                candidates = [
                    str(entry.get(field) or "").strip()
                    for field in ("digitalRelease", "physicalRelease", "inCinemas")
                    if entry.get(field)
                ]
                in_window = [d for d in candidates if len(d) >= 10 and key[0] <= d[:10] <= key[1]]
                if in_window:
                    release_date = min(in_window, key=lambda d: d[:10])
                else:
                    release_date = candidates[0] if candidates else ""
                items.append(
                    {
                        "title": str(entry.get("title") or "").strip(),
                        "year": entry.get("year"),
                        "release_date": str(release_date),
                        "has_file": bool(entry.get("hasFile", False)),
                        "monitored": bool(entry.get("monitored", True)),
                        "tmdb_id": entry.get("tmdbId"),
                        "imdb_id": entry.get("imdbId"),
                        "source": "radarr",
                        "media_type": "movie",
                    }
                )
            self._cached_calendar = items
            self._calendar_cache_key = key
            self._calendar_cache_timestamp = now
            return list(items)
        except Exception as exc:
            logger.warning("Radarr calendar fetch failed: %s", type(exc).__name__)
            return []

    async def search_movies(
        self,
        query: str = "",
        client: Optional[httpx.AsyncClient] = None,
        limit: int = 15,
    ) -> list[dict[str, Any]]:
        """Search cached Radarr movies by title substring/prefix."""
        all_movies = await self.get_movies(client=client)
        if not query or not query.strip():
            return all_movies[:limit]

        q = query.strip().lower()
        starts_with = [m for m in all_movies if m["title"].lower().startswith(q)]
        contains = [m for m in all_movies if q in m["title"].lower() and not m["title"].lower().startswith(q)]
        results = starts_with + contains
        return results[:limit]

    async def get_root_folders(self) -> list[dict[str, Any]]:
        """Fetch available root storage folders from Radarr."""
        if not self.is_configured:
            return []
        url = f"{self.base_url}/api/v3/rootfolder"
        client = self.get_client()
        try:
            resp = await client.get(url, headers=self._get_headers())
            if resp.status_code == 200:
                data = resp.json()
                return data if isinstance(data, list) else []
        except Exception as e:
            logger.error(f"Error fetching root folders from Radarr: {e}")
        return []

    async def get_quality_profiles(self) -> list[dict[str, Any]]:
        """Fetch available quality profiles from Radarr."""
        if not self.is_configured:
            return []
        url = f"{self.base_url}/api/v3/qualityprofile"
        client = self.get_client()
        try:
            resp = await client.get(url, headers=self._get_headers())
            if resp.status_code == 200:
                data = resp.json()
                return data if isinstance(data, list) else []
        except Exception as e:
            logger.error(f"Error fetching quality profiles from Radarr: {e}")
        return []

    async def lookup_movie(self, term: str) -> list[dict[str, Any]]:
        """Look up movie in Radarr using term (tmdbId, imdbId, or title search)."""
        if not self.is_configured or not term:
            return []
        url = f"{self.base_url}/api/v3/movie/lookup"
        client = self.get_client()
        try:
            resp = await client.get(url, headers=self._get_headers(), params={"term": term})
            if resp.status_code == 200:
                data = resp.json()
                return data if isinstance(data, list) else []
        except Exception as e:
            logger.error(f"Error looking up movie in Radarr for term {term}: {e}")
        return []

    async def has_movie(
        self,
        tmdb_id: Optional[int] = None,
        imdb_id: Optional[str] = None,
        title: Optional[str] = None,
    ) -> bool:
        """Check if movie already exists in Radarr library."""
        movies = await self.get_movies()
        clean_imdb = imdb_id.lower() if imdb_id else None
        clean_title = title.strip().lower() if title else None

        for m in movies:
            if tmdb_id and m.get("tmdbId") and int(m["tmdbId"]) == int(tmdb_id):
                return True
            if clean_imdb and m.get("imdbId") and str(m["imdbId"]).lower() == clean_imdb:
                return True
            if clean_title and m.get("title", "").strip().lower() == clean_title:
                return True
        return False

    async def add_movie(
        self,
        movie_data: dict[str, Any],
        root_folder_path: Optional[str] = None,
        quality_profile_id: Optional[int] = None,
        monitored: bool = True,
        search_for_movie: bool = True,
        tags: Optional[list[int]] = None,
        minimum_availability: Optional[str] = None,
    ) -> dict[str, Any]:
        """Add a movie to Radarr library."""
        if not self.is_configured:
            return {"success": False, "error": "Radarr not configured"}

        # Determine root folder
        r_path = root_folder_path or self.config.RADARR_ROOT_FOLDER
        if not r_path:
            folders = await self.get_root_folders()
            if folders:
                r_path = folders[0].get("path")
        if not r_path:
            return {"success": False, "error": "No root folder available in Radarr"}

        # Determine quality profile
        qp_id = quality_profile_id or self.config.RADARR_QUALITY_PROFILE_ID
        if not qp_id:
            profiles = await self.get_quality_profiles()
            if profiles:
                qp_id = profiles[0].get("id")
        if not qp_id:
            return {"success": False, "error": "No quality profile available in Radarr"}

        payload = dict(movie_data)
        payload["rootFolderPath"] = r_path
        payload["qualityProfileId"] = qp_id
        payload["monitored"] = monitored
        payload["addOptions"] = {
            "searchForMovie": search_for_movie,
        }
        if tags:
            payload["tags"] = [int(t) for t in tags]
        if minimum_availability in {"announced", "inCinemas", "released"}:
            payload["minimumAvailability"] = minimum_availability

        url = f"{self.base_url}/api/v3/movie"
        client = self.get_client()
        try:
            resp = await client.post(url, headers=self._get_headers(), json=payload)
            if resp.status_code in (200, 201):
                self.clear_cache()
                return {"success": True, "data": resp.json()}
            return {"success": False, "error": f"Radarr HTTP {resp.status_code}: {resp.text}"}
        except Exception as e:
            logger.error(f"Failed to add movie to Radarr: {e}")
            return {"success": False, "error": str(e)}

    async def get_releases(self, movie_id: int) -> list[dict[str, Any]]:
        """Query Radarr indexers for interactive release selection."""
        if not self.is_configured:
            return []
        url = f"{self.base_url}/api/v3/release"
        client = self.get_client()
        try:
            resp = await client.get(
                url,
                headers=self._get_headers(),
                params={"movieId": int(movie_id)},
                timeout=45.0,
            )
            if resp.status_code != 200:
                raise RuntimeError(f"Radarr returned HTTP {resp.status_code} while searching releases.")
            data = resp.json()
            if not isinstance(data, list):
                raise RuntimeError("Radarr releases response was not a list.")
        except RuntimeError:
            raise
        except Exception as e:
            logger.error("Failed to fetch releases from Radarr: %s", type(e).__name__)
            raise RuntimeError(f"Failed to fetch releases from Radarr ({type(e).__name__}).") from e

        results: list[dict[str, Any]] = []
        for entry in data:
            if not isinstance(entry, dict):
                continue
            q_obj = entry.get("quality")
            if isinstance(q_obj, dict):
                inner_q = q_obj.get("quality")
                q_name = str(
                    (inner_q.get("name") if isinstance(inner_q, dict) else None) or q_obj.get("name") or ""
                ).strip()
            else:
                q_name = str(q_obj or "").strip()
            langs_raw = entry.get("languages") or []
            languages = [
                str(lang.get("name") or "").strip() for lang in langs_raw if isinstance(lang, dict) and lang.get("name")
            ]
            rejections_raw = entry.get("rejections") or []
            rejections = [str(r) for r in rejections_raw if r is not None]
            results.append(
                {
                    "guid": str(entry.get("guid") or ""),
                    "indexer_id": _safe_int(entry.get("indexerId")) or 0,
                    "indexer": str(entry.get("indexer") or "").strip(),
                    "title": str(entry.get("title") or "").strip(),
                    "quality": q_name,
                    "size_bytes": _safe_int(entry.get("size")) or 0,
                    "seeders": _safe_int(entry.get("seeders")),
                    "leechers": _safe_int(entry.get("leechers")),
                    "protocol": str(entry.get("protocol") or "").strip(),
                    "age_days": _safe_int(entry.get("age")),
                    "custom_format_score": _safe_signed_int(entry.get("customFormatScore")),
                    "rejected": bool(entry.get("rejected", False)),
                    "rejections": rejections,
                    "languages": languages,
                }
            )
        return results

    async def grab_release(self, guid: str, indexer_id: int) -> dict[str, Any]:
        """Instruct Radarr to grab a specific release by GUID and indexer ID."""
        if not self.is_configured:
            return {"success": False, "error": "Radarr not configured"}
        url = f"{self.base_url}/api/v3/release"
        client = self.get_client()
        try:
            resp = await client.post(
                url,
                headers=self._get_headers(),
                json={"guid": str(guid), "indexerId": int(indexer_id)},
                timeout=30.0,
            )
            if resp.status_code in (200, 201, 202):
                return {"success": True, "data": resp.json() if resp.content else {}}
            return {"success": False, "error": f"Radarr HTTP {resp.status_code}: {resp.text[:200]}"}
        except Exception as e:
            logger.error("Failed to grab release in Radarr: %s", type(e).__name__)
            return {"success": False, "error": f"Radarr request failed ({type(e).__name__})."}

    async def ensure_tag(
        self,
        label: str,
        *,
        client: Optional[httpx.AsyncClient] = None,
    ) -> int | None:
        """Return existing Radarr tag ID (case-insensitive) or create a new tag."""
        clean = str(label or "").strip()[:64]
        if not clean or not self.is_configured:
            return None
        active = client or self.get_client()
        lower = clean.lower()
        for tag in await self.get_tags(client=active):
            if str(tag.get("label") or "").strip().lower() == lower:
                return _safe_int(tag.get("id"))
        try:
            resp = await active.post(f"{self.base_url}/api/v3/tag", headers=self._get_headers(), json={"label": clean})
            if resp.status_code in (200, 201):
                created = resp.json()
                tid = created.get("id") if isinstance(created, dict) else None
                return _safe_int(tid)
        except Exception as exc:
            logger.warning("Failed to create Radarr tag '%s': %s", clean, type(exc).__name__)
        return None

    async def apply_post_watch_hygiene(
        self,
        *,
        tmdb_id: int | None = None,
        imdb_id: str | None = None,
        title: str = "",
        year: int | None = None,
        unmonitor: bool = False,
        tag_label: str = "",
        client: Optional[httpx.AsyncClient] = None,
    ) -> dict[str, Any]:
        """Optionally unmonitor and/or tag a watched movie in Radarr."""
        if not self.is_configured or (not unmonitor and not str(tag_label or "").strip()):
            return {"status": "skipped", "reason": "disabled_or_unconfigured"}
        active = client or self.get_client()
        movies = await self.get_movies(client=active)
        norm_title = str(title or "").strip().lower()
        norm_imdb = str(imdb_id or "").strip().lower()
        target_tmdb = _safe_int(tmdb_id)
        target_year = _safe_int(year)
        match: dict[str, Any] | None = None
        for movie in movies:
            movie_tmdb = _safe_int(movie.get("tmdb_id") if movie.get("tmdb_id") is not None else movie.get("tmdbId"))
            movie_imdb = str(movie.get("imdb_id") or movie.get("imdbId") or "").strip().lower()
            if target_tmdb is not None and movie_tmdb is not None and movie_tmdb == target_tmdb:
                match = movie
                break
            if norm_imdb and movie_imdb == norm_imdb:
                match = movie
                break
        if match is None and norm_title and target_year is not None:
            for movie in movies:
                if (
                    str(movie.get("title") or "").strip().lower() == norm_title
                    and _safe_int(movie.get("year")) == target_year
                ):
                    match = movie
                    break
        movie_id = _safe_int(match.get("id")) if match is not None else None
        if movie_id is None:
            return {"status": "not_found"}

        get_resp = await active.get(f"{self.base_url}/api/v3/movie/{movie_id}", headers=self._get_headers())
        if get_resp.status_code != 200:
            return {"status": "error", "http_status": get_resp.status_code}
        payload = get_resp.json()
        if not isinstance(payload, dict):
            return {"status": "error", "reason": "invalid_payload"}

        changed = False
        unmonitored = False
        if unmonitor and payload.get("monitored") is not False:
            payload["monitored"] = False
            changed = True
            unmonitored = True
        tag_id: int | None = None
        if str(tag_label or "").strip():
            tag_id = await self.ensure_tag(tag_label, client=active)
            if tag_id is not None:
                tags = [tid for t in (payload.get("tags") or []) if (tid := _safe_int(t)) is not None]
                if tag_id not in tags:
                    tags.append(tag_id)
                    payload["tags"] = tags
                    changed = True
        if not changed:
            return {"status": "unchanged", "movie_id": movie_id}
        put_resp = await active.put(
            f"{self.base_url}/api/v3/movie/{movie_id}",
            headers=self._get_headers(),
            json=payload,
        )
        if put_resp.status_code in (200, 202):
            self.clear_cache()
            return {"status": "updated", "movie_id": movie_id, "unmonitored": unmonitored, "tag_id": tag_id}
        return {"status": "error", "http_status": put_resp.status_code}

    def clear_cache(self) -> None:
        self._cached_movies = []
        self._cache_timestamp = 0.0


def _safe_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    raw = str(value).strip()
    if raw.isdigit():
        return int(raw)
    return None


def _safe_signed_int(value: Any) -> int:
    if value is None or isinstance(value, bool):
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


# Expose parse_radarr_webhook for convenient client module access
