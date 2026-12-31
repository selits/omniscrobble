"""Client for interacting with Sonarr API and parsing Sonarr/Radarr webhooks."""

from __future__ import annotations

import logging
from typing import Any, Optional

import httpx

from app.clocks import Clock, resolve_clock
from app.config import Config
from app.plex_parser import ParsedMedia
from app.transports import TransportFactory, create_http_client

logger = logging.getLogger("sonarr_client")


def map_arr_resolution(quality_val: Any) -> Optional[str]:
    """Map Sonarr/Radarr quality string or dict to Trakt resolution."""
    if not quality_val:
        return None
    if isinstance(quality_val, dict):
        # Could be {"quality": {"name": "WEBDL-1080p", "resolution": 1080}}
        name = quality_val.get("quality", {}).get("name") or quality_val.get("name") or ""
        res_num = quality_val.get("quality", {}).get("resolution") or quality_val.get("resolution")
        s = f"{name} {res_num}".lower()
    else:
        s = str(quality_val).lower()

    if "2160" in s or "4k" in s or "uhd" in s:
        return "uhd_4k"
    elif "1080" in s:
        return "hd_1080p"
    elif "720" in s:
        return "hd_720p"
    elif "480" in s or "576" in s or "dvd" in s or "sdtv" in s:
        return "sd_480p"
    return None


def map_arr_media_type(quality_val: Any) -> str:
    """Map Sonarr/Radarr quality string or dict to Trakt media_type (digital, bluray, dvd)."""
    if not quality_val:
        return "digital"
    if isinstance(quality_val, dict):
        name = quality_val.get("quality", {}).get("name") or quality_val.get("name") or ""
        s = str(name).lower()
    else:
        s = str(quality_val).lower()

    if "bluray" in s or "remux" in s:
        return "bluray"
    elif "dvd" in s:
        return "dvd"
    return "digital"


class SonarrClient:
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
        self.base_url = (base_url if base_url is not None else self.config.SONARR_URL).rstrip("/")
        self.api_key = api_key if api_key is not None else self.config.SONARR_API_KEY
        self._external_client = client
        self._internal_client: Optional[httpx.AsyncClient] = None
        self._cached_series: list[dict[str, Any]] = []
        self._cache_timestamp: float = 0.0
        self._cache_ttl: float = 300.0  # 5 minutes in-memory cache
        self._cached_calendar: list[dict[str, Any]] = []
        self._calendar_cache_key: tuple[str, str] | None = None
        self._calendar_cache_timestamp: float = 0.0
        self._episodes_cache: dict[int, tuple[float, list[dict[str, Any]]]] = {}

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
        """Verify connectivity with Sonarr and return system status details."""
        if not self.is_configured:
            return {"status": "unconfigured", "message": "Sonarr URL or API key not configured"}

        url = f"{self.base_url}/api/v3/system/status"
        client = self.get_client()
        try:
            resp = await client.get(url, headers=self._get_headers())
            if resp.status_code == 200:
                data = resp.json()
                return {
                    "status": "connected",
                    "app_name": data.get("appName", "Sonarr"),
                    "version": data.get("version", "unknown"),
                }
            return {"status": "error", "message": f"Sonarr HTTP {resp.status_code}"}
        except Exception as e:
            return {"status": "error", "message": str(e)}

    async def get_series(
        self,
        client: Optional[httpx.AsyncClient] = None,
        force_refresh: bool = False,
        *,
        raise_on_error: bool = False,
    ) -> list[dict[str, Any]]:
        """Fetch all series from Sonarr, using an in-memory cache."""
        if not self.is_configured:
            if raise_on_error:
                raise RuntimeError("Sonarr is not configured.")
            return []

        now = self._clock()
        if not force_refresh and self._cached_series and (now - self._cache_timestamp < self._cache_ttl):
            return self._cached_series

        url = f"{self.base_url}/api/v3/series"
        active_client = client or self.get_client()

        try:
            resp = await active_client.get(url, headers=self._get_headers())
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, list):
                    simplified = [
                        {
                            "id": s.get("id"),
                            "title": s.get("title", ""),
                            "year": s.get("year"),
                            "tvdbId": s.get("tvdbId"),
                            "tmdbId": s.get("tmdbId"),
                            "imdbId": s.get("imdbId"),
                            "status": s.get("status", ""),
                            "monitored": s.get("monitored", True),
                            "tags": list(s.get("tags") or []),
                            "seriesType": s.get("seriesType", ""),
                            "statistics": s.get("statistics") if isinstance(s.get("statistics"), dict) else {},
                        }
                        for s in data
                        if s.get("title")
                    ]
                    # Sort alphabetically
                    simplified.sort(key=lambda x: x["title"].lower())
                    self._cached_series = simplified
                    self._cache_timestamp = now
                    return self._cached_series
                if raise_on_error:
                    raise RuntimeError("Sonarr series response was not a list.")
            else:
                logger.warning(f"Sonarr API returned status {resp.status_code}: {resp.text[:200]}")
                if raise_on_error:
                    raise RuntimeError(f"Sonarr returned HTTP {resp.status_code}.")
        except RuntimeError:
            raise
        except Exception as e:
            logger.error(f"Failed to fetch series from Sonarr ({url}): {e}")
            if raise_on_error:
                raise RuntimeError(f"Failed to fetch series from Sonarr: {e}") from e

        return self._cached_series

    async def get_tags(
        self,
        client: Optional[httpx.AsyncClient] = None,
        *,
        raise_on_error: bool = False,
    ) -> list[dict[str, Any]]:
        """Fetch configured tags from Sonarr."""
        if not self.is_configured:
            if raise_on_error:
                raise RuntimeError("Sonarr is not configured.")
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
                    raise RuntimeError("Sonarr tags response was not a list.")
            elif raise_on_error:
                raise RuntimeError(f"Sonarr tags returned HTTP {resp.status_code}.")
        except RuntimeError:
            raise
        except Exception as e:
            logger.warning(f"Failed to fetch tags from Sonarr ({url}): {e}")
            if raise_on_error:
                raise RuntimeError(f"Failed to fetch tags from Sonarr: {e}") from e
        return []

    async def get_calendar(
        self,
        start: str,
        end: str,
        *,
        client: Optional[httpx.AsyncClient] = None,
        force_refresh: bool = False,
        raise_on_error: bool = False,
    ) -> list[dict[str, Any]]:
        """Fetch upcoming episodes from Sonarr calendar API with short in-memory caching."""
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
                params={"start": key[0], "end": key[1], "includeSeries": "true"},
                headers=self._get_headers(),
            )
            if resp.status_code != 200:
                logger.warning("Sonarr calendar request returned HTTP %s", resp.status_code)
                if raise_on_error:
                    raise RuntimeError(f"Sonarr calendar request failed (HTTP {resp.status_code})")
                return []
            data = resp.json()
            if not isinstance(data, list):
                return []
            items: list[dict[str, Any]] = []
            for entry in data:
                if not isinstance(entry, dict):
                    continue
                series_raw = entry.get("series")
                series: dict[str, Any] = series_raw if isinstance(series_raw, dict) else {}
                air_date = entry.get("airDateUtc") or entry.get("airDate") or ""
                items.append(
                    {
                        "series_title": str(series.get("title") or entry.get("seriesTitle") or "").strip(),
                        "episode_title": str(entry.get("title") or "").strip(),
                        "season": entry.get("seasonNumber"),
                        "episode": entry.get("episodeNumber"),
                        "air_date": str(air_date),
                        "has_file": bool(entry.get("hasFile", False)),
                        "monitored": bool(entry.get("monitored", True)),
                        "tvdb_id": series.get("tvdbId"),
                        "imdb_id": series.get("imdbId"),
                        "source": "sonarr",
                        "media_type": "episode",
                    }
                )
            self._cached_calendar = items
            self._calendar_cache_key = key
            self._calendar_cache_timestamp = now
            return list(items)
        except Exception as exc:
            logger.warning("Sonarr calendar fetch failed: %s", type(exc).__name__)
            if raise_on_error:
                raise
            return []

    async def get_episodes(
        self,
        series_id: int,
        *,
        client: Optional[httpx.AsyncClient] = None,
        force_refresh: bool = False,
    ) -> list[dict[str, Any]]:
        """Fetch episodes for a Sonarr series with short per-series in-memory caching."""
        if not self.is_configured or series_id <= 0:
            return []

        now = self._clock()
        cached = self._episodes_cache.get(series_id)
        if not force_refresh and cached is not None and (now - cached[0] < self._cache_ttl):
            return list(cached[1])

        url = f"{self.base_url}/api/v3/episode"
        active_client = client or self.get_client()
        try:
            resp = await active_client.get(
                url,
                params={"seriesId": series_id},
                headers=self._get_headers(),
            )
            if resp.status_code != 200:
                logger.warning("Sonarr episode list request returned HTTP %s", resp.status_code)
                return []
            data = resp.json()
            if not isinstance(data, list):
                return []
            items: list[dict[str, Any]] = []
            for entry in data:
                if not isinstance(entry, dict):
                    continue
                items.append(
                    {
                        "season": entry.get("seasonNumber"),
                        "episode": entry.get("episodeNumber"),
                        "title": str(entry.get("title") or "").strip(),
                        "has_file": bool(entry.get("hasFile", False)),
                        "monitored": bool(entry.get("monitored", True)),
                        "air_date": str(entry.get("airDateUtc") or entry.get("airDate") or ""),
                    }
                )
            self._episodes_cache[series_id] = (now, items)
            return list(items)
        except Exception as exc:
            logger.warning("Sonarr episode list fetch failed: %s", type(exc).__name__)
            return []

    async def search_series(
        self,
        query: str = "",
        client: Optional[httpx.AsyncClient] = None,
        limit: int = 15,
        exclude: Optional[list[str] | set[str]] = None,
    ) -> list[dict[str, Any]]:
        """Search cached Sonarr series by title substring/prefix, optionally excluding series."""
        all_series = await self.get_series(client=client)
        if exclude:
            exclude_set = {e.strip().lower() for e in exclude if e and e.strip()}
            all_series = [s for s in all_series if s.get("title", "").strip().lower() not in exclude_set]

        if not query or not query.strip():
            return all_series[:limit]

        q = query.strip().lower()
        starts_with = [s for s in all_series if s["title"].lower().startswith(q)]
        contains = [s for s in all_series if q in s["title"].lower() and not s["title"].lower().startswith(q)]
        results = starts_with + contains
        return results[:limit]

    async def get_root_folders(self) -> list[dict[str, Any]]:
        """Fetch available root storage folders from Sonarr."""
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
            logger.error(f"Error fetching root folders from Sonarr: {e}")
        return []

    async def get_quality_profiles(self) -> list[dict[str, Any]]:
        """Fetch available quality profiles from Sonarr."""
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
            logger.error(f"Error fetching quality profiles from Sonarr: {e}")
        return []

    async def lookup_series(self, term: str) -> list[dict[str, Any]]:
        """Look up series in Sonarr using term (tvdbId, imdbId, or title search)."""
        if not self.is_configured or not term:
            return []
        url = f"{self.base_url}/api/v3/series/lookup"
        client = self.get_client()
        try:
            resp = await client.get(url, headers=self._get_headers(), params={"term": term})
            if resp.status_code == 200:
                data = resp.json()
                return data if isinstance(data, list) else []
        except Exception as e:
            logger.error(f"Error looking up series in Sonarr for term {term}: {e}")
        return []

    async def has_series(
        self,
        tvdb_id: Optional[int] = None,
        imdb_id: Optional[str] = None,
        title: Optional[str] = None,
    ) -> bool:
        """Check if series already exists in Sonarr library."""
        series_list = await self.get_series()
        clean_imdb = imdb_id.lower() if imdb_id else None
        clean_title = title.strip().lower() if title else None

        for s in series_list:
            if tvdb_id and s.get("tvdbId") and int(s["tvdbId"]) == int(tvdb_id):
                return True
            if clean_imdb and s.get("imdbId") and str(s["imdbId"]).lower() == clean_imdb:
                return True
            if clean_title and s.get("title", "").strip().lower() == clean_title:
                return True
        return False

    async def add_series(
        self,
        series_data: dict[str, Any],
        root_folder_path: Optional[str] = None,
        quality_profile_id: Optional[int] = None,
        monitored: bool = True,
        search_for_missing_episodes: bool = True,
        monitor_option: str = "all",
        tags: Optional[list[int]] = None,
    ) -> dict[str, Any]:
        """Add a TV series to Sonarr library."""
        if not self.is_configured:
            return {"success": False, "error": "Sonarr not configured"}

        # Determine root folder
        r_path = root_folder_path or self.config.SONARR_ROOT_FOLDER
        if not r_path:
            folders = await self.get_root_folders()
            if folders:
                r_path = folders[0].get("path")
        if not r_path:
            return {"success": False, "error": "No root folder available in Sonarr"}

        # Determine quality profile
        qp_id = quality_profile_id or self.config.SONARR_QUALITY_PROFILE_ID
        if not qp_id:
            profiles = await self.get_quality_profiles()
            if profiles:
                qp_id = profiles[0].get("id")
        if not qp_id:
            return {"success": False, "error": "No quality profile available in Sonarr"}

        payload = dict(series_data)
        payload["rootFolderPath"] = r_path
        payload["qualityProfileId"] = qp_id
        payload["monitored"] = monitored
        payload["monitor"] = monitor_option if monitor_option in {"all", "future", "missing", "none"} else "all"
        payload["seasonFolder"] = True
        payload["addOptions"] = {
            "searchForMissingEpisodes": search_for_missing_episodes,
        }
        if tags:
            payload["tags"] = [int(t) for t in tags]

        url = f"{self.base_url}/api/v3/series"
        client = self.get_client()
        try:
            resp = await client.post(url, headers=self._get_headers(), json=payload)
            if resp.status_code in (200, 201):
                self.clear_cache()
                return {"success": True, "data": resp.json()}
            return {"success": False, "error": f"Sonarr HTTP {resp.status_code}: {resp.text}"}
        except Exception as e:
            logger.error(f"Failed to add series to Sonarr: {e}")
            return {"success": False, "error": str(e)}

    async def get_releases(
        self,
        series_id: int,
        *,
        season_number: Optional[int] = None,
        episode_id: Optional[int] = None,
    ) -> list[dict[str, Any]]:
        """Query Sonarr indexers for interactive release selection."""
        if not self.is_configured:
            return []
        params: dict[str, int]
        if episode_id is not None:
            params = {"episodeId": int(episode_id)}
        else:
            params = {"seriesId": int(series_id)}
            if season_number is not None:
                params["seasonNumber"] = int(season_number)
        url = f"{self.base_url}/api/v3/release"
        client = self.get_client()
        try:
            resp = await client.get(
                url,
                headers=self._get_headers(),
                params=params,
                timeout=45.0,
            )
            if resp.status_code != 200:
                raise RuntimeError(f"Sonarr returned HTTP {resp.status_code} while searching releases.")
            data = resp.json()
            if not isinstance(data, list):
                raise RuntimeError("Sonarr releases response was not a list.")
        except RuntimeError:
            raise
        except Exception as e:
            logger.error("Failed to fetch releases from Sonarr: %s", type(e).__name__)
            raise RuntimeError(f"Failed to fetch releases from Sonarr ({type(e).__name__}).") from e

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
            ep_nums_raw = entry.get("episodeNumbers") or []
            episode_numbers = [num for raw_num in ep_nums_raw if (num := _safe_int(raw_num)) is not None]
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
                    "full_season": bool(entry.get("fullSeason", False)),
                    "season_number": _safe_int(entry.get("seasonNumber")),
                    "episode_numbers": episode_numbers,
                }
            )
        return results

    async def grab_release(self, guid: str, indexer_id: int) -> dict[str, Any]:
        """Instruct Sonarr to grab a specific release by GUID and indexer ID."""
        if not self.is_configured:
            return {"success": False, "error": "Sonarr not configured"}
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
            return {"success": False, "error": f"Sonarr HTTP {resp.status_code}: {resp.text[:200]}"}
        except Exception as e:
            logger.error("Failed to grab release in Sonarr: %s", type(e).__name__)
            return {"success": False, "error": f"Sonarr request failed ({type(e).__name__})."}

    async def ensure_tag(
        self,
        label: str,
        *,
        client: Optional[httpx.AsyncClient] = None,
    ) -> int | None:
        """Return existing Sonarr tag ID (case-insensitive) or create a new tag."""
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
            logger.warning("Failed to create Sonarr tag '%s': %s", clean, type(exc).__name__)
        return None

    async def apply_post_watch_hygiene(
        self,
        *,
        tvdb_id: int | None = None,
        imdb_id: str | None = None,
        title: str = "",
        year: int | None = None,
        unmonitor_if_ended: bool = False,
        tag_label: str = "",
        client: Optional[httpx.AsyncClient] = None,
    ) -> dict[str, Any]:
        """Optionally unmonitor an ended series and/or tag it in Sonarr."""
        if not self.is_configured or (not unmonitor_if_ended and not str(tag_label or "").strip()):
            return {"status": "skipped", "reason": "disabled_or_unconfigured"}
        active = client or self.get_client()
        series_list = await self.get_series(client=active)
        norm_title = str(title or "").strip().lower()
        norm_imdb = str(imdb_id or "").strip().lower()
        target_tvdb = _safe_int(tvdb_id)
        target_year = _safe_int(year)
        match: dict[str, Any] | None = None
        for show in series_list:
            show_tvdb = _safe_int(show.get("tvdb_id") if show.get("tvdb_id") is not None else show.get("tvdbId"))
            show_imdb = str(show.get("imdb_id") or show.get("imdbId") or "").strip().lower()
            if target_tvdb is not None and show_tvdb is not None and show_tvdb == target_tvdb:
                match = show
                break
            if norm_imdb and show_imdb == norm_imdb:
                match = show
                break
        if match is None and norm_title and target_year is not None:
            for show in series_list:
                if (
                    str(show.get("title") or "").strip().lower() == norm_title
                    and _safe_int(show.get("year")) == target_year
                ):
                    match = show
                    break
        series_id = _safe_int(match.get("id")) if match is not None else None
        if series_id is None:
            return {"status": "not_found"}

        get_resp = await active.get(f"{self.base_url}/api/v3/series/{series_id}", headers=self._get_headers())
        if get_resp.status_code != 200:
            return {"status": "error", "http_status": get_resp.status_code}
        payload = get_resp.json()
        if not isinstance(payload, dict):
            return {"status": "error", "reason": "invalid_payload"}

        changed = False
        unmonitored = False
        is_ended = str(payload.get("status") or "").strip().lower() == "ended"
        if unmonitor_if_ended and is_ended and payload.get("monitored") is not False:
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
            return {"status": "unchanged", "series_id": series_id}
        put_resp = await active.put(
            f"{self.base_url}/api/v3/series/{series_id}",
            headers=self._get_headers(),
            json=payload,
        )
        if put_resp.status_code in (200, 202):
            self.clear_cache()
            return {"status": "updated", "series_id": series_id, "unmonitored": unmonitored, "tag_id": tag_id}
        return {"status": "error", "http_status": put_resp.status_code}

    def clear_cache(self) -> None:
        self._cached_series = []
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


def parse_sonarr_webhook(payload: dict[str, Any]) -> tuple[str, Optional[dict[str, Any]], Optional[ParsedMedia]]:
    """Parse an incoming Sonarr webhook payload.

    Returns:
        (event_type, trakt_collection_payload, parsed_media)
    """
    event_type = payload.get("eventType", "")
    if event_type == "Test":
        return ("test", None, None)

    if event_type in ("SeriesDelete", "SeriesAdd"):
        series = payload.get("series")
        if not isinstance(series, dict):
            return ("invalid", None, None)
        series_title = str(series.get("title") or "").strip()
        series_year = series.get("year")
        tvdb_id = series.get("tvdbId")
        tmdb_id = series.get("tmdbId")
        imdb_id = series.get("imdbId")
        if not series_title:
            return ("invalid", None, None)
        event_ids: dict[str, Any] = {}
        if tvdb_id is not None:
            try:
                event_ids["tvdb"] = int(tvdb_id)
            except (TypeError, ValueError):
                pass
        if tmdb_id is not None:
            try:
                event_ids["tmdb"] = int(tmdb_id)
            except (TypeError, ValueError):
                pass
        if imdb_id:
            event_ids["imdb"] = str(imdb_id)
        action_key = "series_delete" if event_type == "SeriesDelete" else "series_add"
        parsed = ParsedMedia(
            event=f"sonarr.{action_key}",
            username="Sonarr",
            media_type="show",
            title=series_title,
            show_title=series_title,
            show_year=series_year,
            ids=event_ids,
            raw_payload=payload,
        )
        return (action_key, None, parsed)

    if event_type not in ("Download", "Upgrade"):
        return ("ignored", None, None)

    series = payload.get("series", {})
    series_title = series.get("title", "")
    series_year = series.get("year")
    tvdb_id = series.get("tvdbId")
    tmdb_id = series.get("tmdbId")
    imdb_id = series.get("imdbId")

    episodes = payload.get("episodes", [])
    if not episodes and "episode" in payload:
        episodes = [payload["episode"]]

    if not series_title or not episodes:
        return ("invalid", None, None)

    season_num = episodes[0].get("seasonNumber", 1)
    ep_numbers = [ep.get("episodeNumber") for ep in episodes if ep.get("episodeNumber") is not None]
    if not ep_numbers:
        ep_numbers = [1]

    ep_title = episodes[0].get("title", "")

    # Quality inspection
    episode_file = payload.get("episodeFile", {})
    quality_raw = episode_file.get("quality") or payload.get("release", {}).get("quality")
    resolution = map_arr_resolution(quality_raw)
    media_type = map_arr_media_type(quality_raw)

    show_ids: dict[str, Any] = {}
    if tvdb_id is not None:
        try:
            show_ids["tvdb"] = int(tvdb_id)
        except (TypeError, ValueError):
            pass
    if tmdb_id is not None:
        try:
            show_ids["tmdb"] = int(tmdb_id)
        except (TypeError, ValueError):
            pass
    if imdb_id:
        show_ids["imdb"] = str(imdb_id)

    # Build Trakt collection payload
    episode_entries = []
    for ep_num in ep_numbers:
        entry: dict[str, Any] = {
            "number": ep_num,
            "media_type": media_type,
        }
        if resolution:
            entry["resolution"] = resolution
        episode_entries.append(entry)

    show_obj: dict[str, Any] = {
        "title": series_title,
        "seasons": [
            {
                "number": season_num,
                "episodes": episode_entries,
            }
        ],
    }
    if series_year:
        show_obj["year"] = series_year
    if show_ids:
        show_obj["ids"] = show_ids

    trakt_payload = {"shows": [show_obj]}

    # Build ParsedMedia for notifications and logging
    parsed = ParsedMedia(
        event="sonarr.download",
        username="Sonarr",
        media_type="episode",
        title=ep_title or f"Episode {ep_numbers[0]}",
        show_title=series_title,
        show_year=series_year,
        season=season_num,
        episode=ep_numbers[0],
        video_resolution=resolution,
        ids=show_ids,
        raw_payload=payload,
    )

    return ("download", trakt_payload, parsed)


def parse_radarr_webhook(payload: dict[str, Any]) -> tuple[str, Optional[dict[str, Any]], Optional[ParsedMedia]]:
    """Parse an incoming Radarr webhook payload.

    Returns:
        (event_type, trakt_collection_payload, parsed_media)
    """
    event_type = payload.get("eventType", "")
    if event_type == "Test":
        return ("test", None, None)

    if event_type in ("MovieDelete", "MovieAdded"):
        movie = payload.get("movie")
        if not isinstance(movie, dict):
            return ("invalid", None, None)
        movie_title = str(movie.get("title") or "").strip()
        movie_year = movie.get("year")
        tmdb_id = movie.get("tmdbId")
        imdb_id = movie.get("imdbId")
        if not movie_title:
            return ("invalid", None, None)
        event_ids: dict[str, Any] = {}
        if tmdb_id is not None:
            try:
                event_ids["tmdb"] = int(tmdb_id)
            except (TypeError, ValueError):
                pass
        if imdb_id:
            event_ids["imdb"] = str(imdb_id)
        action_key = "movie_delete" if event_type == "MovieDelete" else "movie_add"
        parsed = ParsedMedia(
            event=f"radarr.{action_key}",
            username="Radarr",
            media_type="movie",
            title=movie_title,
            year=movie_year,
            ids=event_ids,
            raw_payload=payload,
        )
        return (action_key, None, parsed)

    if event_type not in ("Download", "Upgrade"):
        return ("ignored", None, None)

    movie = payload.get("movie", {})
    movie_title = movie.get("title", "")
    movie_year = movie.get("year")
    tmdb_id = movie.get("tmdbId")
    imdb_id = movie.get("imdbId")

    if not movie_title:
        return ("invalid", None, None)

    movie_file = payload.get("movieFile", {})
    quality_raw = movie_file.get("quality") or payload.get("release", {}).get("quality")
    resolution = map_arr_resolution(quality_raw)
    media_type = map_arr_media_type(quality_raw)

    movie_ids: dict[str, Any] = {}
    if tmdb_id:
        movie_ids["tmdb"] = int(tmdb_id)
    if imdb_id:
        movie_ids["imdb"] = str(imdb_id)

    movie_obj: dict[str, Any] = {
        "title": movie_title,
        "media_type": media_type,
    }
    if movie_year:
        movie_obj["year"] = movie_year
    if movie_ids:
        movie_obj["ids"] = movie_ids
    if resolution:
        movie_obj["resolution"] = resolution

    trakt_payload = {"movies": [movie_obj]}

    parsed = ParsedMedia(
        event="radarr.download",
        username="Radarr",
        media_type="movie",
        title=movie_title,
        year=movie_year,
        video_resolution=resolution,
        ids=movie_ids,
        raw_payload=payload,
    )

    return ("download", trakt_payload, parsed)
