"""Authoritative runtime validation and catalog enrichment for timed manual playback."""

from __future__ import annotations

import logging
import math
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from app.media_identity import (
    catalog_runtime_ms,
    conflicting_ids,
    identifier,
    match_identity,
    positive_number,
)

if TYPE_CHECKING:
    from app.clients.tmdb_client import TMDbClient
    from app.clients.trakt_client import TraktClient
    from app.plex_parser import ParsedMedia

logger = logging.getLogger("omniscrobble.manual_runtime")

MAX_MANUAL_RUNTIME_MS = 24 * 60 * 60 * 1000  # 24 hours
MIN_MANUAL_DURATION_MS = 1_000  # 1 second floor for explicit millisecond test/API values
MAX_MANUAL_DURATION_MINUTES = 24 * 60  # 1440 minutes
RUNTIME_CACHE_MAX_ENTRIES = 256
RUNTIME_CACHE_TTL_SECONDS = 3600.0
ALLOWED_RUNTIME_SOURCES = frozenset(
    {"catalog_search", "catalog_detail", "tmdb_detail", "user_input", "request_duration", "unavailable"}
)


@dataclass(frozen=True)
class RuntimeResolution:
    duration_ms: int | None
    source: str
    reason_code: str
    enriched_ids: dict[str, Any] = field(default_factory=dict)
    enriched_show_ids: dict[str, Any] = field(default_factory=dict)


def normalize_explicit_duration(
    duration_ms: object = None,
    duration_minutes: object = None,
    *,
    requested_source: str | None = None,
) -> tuple[int | None, str | None]:
    """Validate explicit runtime inputs without ever confusing minutes with milliseconds."""
    has_ms = duration_ms is not None
    has_min = duration_minutes is not None
    if not has_ms and not has_min:
        return None, None

    normalized_ms: int | None = None
    if has_ms:
        if isinstance(duration_ms, bool) or not isinstance(duration_ms, (int, float)):
            raise ValueError("duration_ms must be a positive integer number of milliseconds.")
        ms_val = float(duration_ms)
        if not math.isfinite(ms_val) or not ms_val.is_integer():
            raise ValueError("duration_ms must be a finite integer number of milliseconds.")
        normalized_ms = int(ms_val)
        if normalized_ms < MIN_MANUAL_DURATION_MS or normalized_ms > MAX_MANUAL_RUNTIME_MS:
            raise ValueError(
                f"duration_ms must be between {MIN_MANUAL_DURATION_MS} and {MAX_MANUAL_RUNTIME_MS} milliseconds."
            )

    normalized_from_minutes: int | None = None
    if has_min:
        if isinstance(duration_minutes, bool) or not isinstance(duration_minutes, (int, float)):
            raise ValueError("duration_minutes must be a positive number of minutes.")
        min_val = float(duration_minutes)
        if not math.isfinite(min_val) or min_val <= 0 or min_val > MAX_MANUAL_DURATION_MINUTES:
            raise ValueError(f"duration_minutes must be greater than 0 and at most {MAX_MANUAL_DURATION_MINUTES}.")
        normalized_from_minutes = int(round(min_val * 60_000))
        if normalized_from_minutes < MIN_MANUAL_DURATION_MS or normalized_from_minutes > MAX_MANUAL_RUNTIME_MS:
            raise ValueError("duration_minutes converted to an out-of-range duration.")

    if normalized_ms is not None and normalized_from_minutes is not None:
        if abs(normalized_ms - normalized_from_minutes) > 1000:
            raise ValueError("Conflicting duration_ms and duration_minutes values were supplied.")

    resolved_ms = normalized_ms if normalized_ms is not None else normalized_from_minutes
    if requested_source and requested_source in {"catalog_search", "user_input", "request_duration"}:
        source = requested_source
    elif has_min:
        source = "user_input"
    else:
        source = "request_duration"
    return resolved_ms, source


def _safe_runtime_ms(value: object) -> int | None:
    runtime_ms = catalog_runtime_ms(value)
    if runtime_ms is None:
        return None
    if runtime_ms < 60_000 or runtime_ms > MAX_MANUAL_RUNTIME_MS:
        return None
    return runtime_ms


def _clean_ids(raw: object) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        return {}
    cleaned: dict[str, Any] = {}
    for key in ("trakt", "imdb", "tmdb", "tvdb", "slug"):
        val = identifier(raw.get(key))
        if val is not None:
            cleaned[key] = int(val) if key in {"trakt", "tmdb", "tvdb"} and val.isascii() and val.isdecimal() else val
    return cleaned


def _merge_non_conflicting_ids(existing: Mapping[str, Any], incoming: Mapping[str, Any]) -> dict[str, Any]:
    merged = dict(existing)
    for key, val in incoming.items():
        if key not in merged or merged[key] in (None, ""):
            merged[key] = val
    return merged


class ManualRuntimeResolver:
    """Resolve and verify movie/episode catalog runtime with a bounded TTL cache."""

    def __init__(
        self,
        *,
        trakt: TraktClient | None = None,
        tmdb: TMDbClient | None = None,
        clock: Callable[[], float] | None = None,
        cache_ttl_seconds: float = RUNTIME_CACHE_TTL_SECONDS,
        max_cache_entries: int = RUNTIME_CACHE_MAX_ENTRIES,
    ) -> None:
        self.trakt = trakt
        self.tmdb = tmdb
        self._clock = clock or time.time
        self._cache_ttl = cache_ttl_seconds
        self._max_entries = max_cache_entries
        self._cache: OrderedDict[tuple[object, ...], tuple[float, RuntimeResolution]] = OrderedDict()

    def _cache_key(self, media: ParsedMedia) -> tuple[object, ...]:
        if media.media_type == "episode":
            show_ids = tuple(sorted((k, str(v)) for k, v in _clean_ids(media.show_ids).items()))
            ep_ids = tuple(
                sorted((k, str(v)) for k, v in (_clean_ids(media.ids) if media.ids_scope != "show" else {}).items())
            )
            return (
                "episode",
                media.show_title or "",
                media.show_year,
                media.season,
                media.episode,
                show_ids,
                ep_ids,
                media.ids_scope,
            )
        ids = tuple(sorted((k, str(v)) for k, v in _clean_ids(media.ids).items()))
        return ("movie", media.title, media.year, ids)

    def _get_cached(self, key: tuple[object, ...]) -> RuntimeResolution | None:
        item = self._cache.get(key)
        if item is None:
            return None
        cached_at, resolution = item
        if self._clock() - cached_at > self._cache_ttl:
            self._cache.pop(key, None)
            return None
        self._cache.move_to_end(key)
        return resolution

    def _put_cached(self, key: tuple[object, ...], resolution: RuntimeResolution) -> None:
        if resolution.duration_ms is None:
            return
        self._cache[key] = (self._clock(), resolution)
        self._cache.move_to_end(key)
        while len(self._cache) > self._max_entries:
            self._cache.popitem(last=False)

    async def resolve(self, media: ParsedMedia) -> RuntimeResolution:
        key = self._cache_key(media)
        cached = self._get_cached(key)
        if cached is not None:
            return cached

        m_type = str(media.media_type or "movie").strip().lower()
        if m_type == "episode":
            resolution = await self._resolve_episode(media)
        elif m_type == "movie":
            resolution = await self._resolve_movie(media)
        else:
            return RuntimeResolution(None, "unavailable", "runtime_unavailable")

        self._put_cached(key, resolution)
        return resolution

    def _verify_movie_candidate(self, media: ParsedMedia, candidate: Mapping[str, Any]) -> tuple[bool, dict[str, Any]]:
        cand_ids = _clean_ids(candidate.get("ids"))
        expected_identity = match_identity("movie", media.ids, media.title, media.year)
        cand_identity = match_identity("movie", cand_ids, candidate.get("title"), candidate.get("year"))
        if conflicting_ids(expected_identity, cand_identity):
            return False, {}
        shared_id = bool(set(expected_identity.ids.items()) & set(cand_identity.ids.items()))
        if not shared_id:
            if not expected_identity.title or expected_identity.title != cand_identity.title:
                return False, {}
            if (
                expected_identity.year is not None
                and cand_identity.year is not None
                and expected_identity.year != cand_identity.year
            ):
                return False, {}
            if expected_identity.year is None or cand_identity.year is None:
                return False, {}
        return True, _merge_non_conflicting_ids(media.ids, cand_ids)

    async def _resolve_movie(self, media: ParsedMedia) -> RuntimeResolution:
        ids = _clean_ids(media.ids)
        saw_error = False
        saw_mismatch = False

        if self.trakt is not None:
            trakt_id = ids.get("trakt")
            if trakt_id is not None:
                try:
                    detail = await self.trakt.get_movie_details(trakt_id)
                except Exception as exc:
                    logger.debug("Trakt movie detail lookup failed: %s", exc)
                    detail = None
                    saw_error = True
                if isinstance(detail, dict):
                    ok, merged = self._verify_movie_candidate(media, detail)
                    if not ok:
                        saw_mismatch = True
                    else:
                        runtime_ms = _safe_runtime_ms(detail.get("runtime"))
                        if runtime_ms is not None:
                            return RuntimeResolution(runtime_ms, "catalog_detail", "catalog_detail_runtime", merged)

            for provider in ("imdb", "tmdb"):
                ext_val = ids.get(provider)
                if ext_val is None:
                    continue
                try:
                    rows = await self.trakt.lookup_by_external_id(provider, ext_val, media_type="movie")
                except Exception as exc:
                    logger.debug("Trakt external ID lookup failed (%s): %s", provider, exc)
                    rows = []
                    saw_error = True
                movie_rows = [
                    r["movie"]
                    for r in rows
                    if isinstance(r, Mapping) and r.get("type") == "movie" and isinstance(r.get("movie"), Mapping)
                ]
                if len(movie_rows) == 1:
                    ok, merged = self._verify_movie_candidate(media, movie_rows[0])
                    if not ok:
                        saw_mismatch = True
                    else:
                        runtime_ms = _safe_runtime_ms(movie_rows[0].get("runtime"))
                        if runtime_ms is not None:
                            return RuntimeResolution(runtime_ms, "catalog_detail", "catalog_detail_runtime", merged)
                elif len(movie_rows) > 1:
                    saw_mismatch = True

        tmdb_id = ids.get("tmdb")
        if self.tmdb is not None and self.tmdb.is_configured() and tmdb_id is not None:
            try:
                tmdb_detail = await self.tmdb.get_movie_details(tmdb_id)
            except Exception as exc:
                logger.debug("TMDb movie detail lookup failed: %s", exc)
                tmdb_detail = None
                saw_error = True
            if isinstance(tmdb_detail, dict):
                release_year = positive_number(str(tmdb_detail.get("release_date") or "")[:4], minimum=1000)
                cand = {
                    "title": tmdb_detail.get("title") or tmdb_detail.get("original_title") or "",
                    "year": release_year,
                    "ids": {
                        "tmdb": tmdb_detail.get("id"),
                        "imdb": tmdb_detail.get("imdb_id"),
                    },
                }
                ok, merged = self._verify_movie_candidate(media, cand)
                if not ok:
                    saw_mismatch = True
                else:
                    runtime_ms = _safe_runtime_ms(tmdb_detail.get("runtime"))
                    if runtime_ms is not None:
                        return RuntimeResolution(runtime_ms, "tmdb_detail", "tmdb_detail_runtime", merged)

        if saw_mismatch:
            return RuntimeResolution(None, "unavailable", "runtime_identity_mismatch")
        if saw_error:
            return RuntimeResolution(None, "unavailable", "runtime_lookup_failed")
        return RuntimeResolution(None, "unavailable", "runtime_unavailable")

    async def _resolve_episode(self, media: ParsedMedia) -> RuntimeResolution:
        season = positive_number(media.season, minimum=0)
        episode = positive_number(media.episode, minimum=1)
        if season is None or episode is None:
            return RuntimeResolution(None, "unavailable", "runtime_unavailable")

        # Never leak episode-scoped IDs into show-level lookups, and never use
        # show average runtime as verified episode runtime.
        show_ids = _clean_ids(media.show_ids)
        saw_error = False
        saw_mismatch = False

        if self.trakt is not None:
            show_trakt_id = show_ids.get("trakt")
            if show_trakt_id is None:
                for provider in ("imdb", "tmdb", "tvdb"):
                    ext_val = show_ids.get(provider)
                    if ext_val is None:
                        continue
                    try:
                        rows = await self.trakt.lookup_by_external_id(provider, ext_val, media_type="show")
                    except Exception as exc:
                        logger.debug("Trakt show ID lookup failed (%s): %s", provider, exc)
                        rows = []
                        saw_error = True
                    show_rows = [
                        r["show"]
                        for r in rows
                        if isinstance(r, Mapping) and r.get("type") == "show" and isinstance(r.get("show"), Mapping)
                    ]
                    if len(show_rows) == 1:
                        cand_show = show_rows[0]
                        cand_show_ids = _clean_ids(cand_show.get("ids"))
                        expected_show = match_identity("show", show_ids, media.show_title, media.show_year)
                        got_show = match_identity("show", cand_show_ids, cand_show.get("title"), cand_show.get("year"))
                        if conflicting_ids(expected_show, got_show):
                            saw_mismatch = True
                        else:
                            show_trakt_id = cand_show_ids.get("trakt")
                            show_ids = _merge_non_conflicting_ids(show_ids, cand_show_ids)
                            break
                    elif len(show_rows) > 1:
                        saw_mismatch = True

            if show_trakt_id is not None:
                try:
                    ep_detail = await self.trakt.get_episode_details(show_trakt_id, season, episode)
                except Exception as exc:
                    logger.debug("Trakt episode detail lookup failed: %s", exc)
                    ep_detail = None
                    saw_error = True
                if isinstance(ep_detail, dict):
                    ep_season = positive_number(ep_detail.get("season"), minimum=0)
                    ep_number = positive_number(ep_detail.get("number"), minimum=1)
                    if ep_season != season or ep_number != episode:
                        saw_mismatch = True
                    else:
                        ep_ids = _clean_ids(ep_detail.get("ids"))
                        existing_ep_ids = _clean_ids(media.ids) if media.ids_scope != "show" else {}
                        if existing_ep_ids and conflicting_ids(
                            match_identity("episode", existing_ep_ids, media.title, None),
                            match_identity("episode", ep_ids, ep_detail.get("title"), None),
                        ):
                            saw_mismatch = True
                        else:
                            runtime_ms = _safe_runtime_ms(ep_detail.get("runtime"))
                            if runtime_ms is not None:
                                return RuntimeResolution(
                                    runtime_ms,
                                    "catalog_detail",
                                    "catalog_detail_runtime",
                                    enriched_ids=ep_ids,
                                    enriched_show_ids=dict(show_ids),
                                )

        show_tmdb_id = show_ids.get("tmdb")
        if self.tmdb is not None and self.tmdb.is_configured() and show_tmdb_id is not None:
            try:
                tmdb_ep = await self.tmdb.get_episode_details(show_tmdb_id, season, episode)
            except Exception as exc:
                logger.debug("TMDb episode detail lookup failed: %s", exc)
                tmdb_ep = None
                saw_error = True
            if isinstance(tmdb_ep, dict):
                ep_season = positive_number(tmdb_ep.get("season_number"), minimum=0)
                ep_number = positive_number(tmdb_ep.get("episode_number"), minimum=1)
                if ep_season != season or ep_number != episode:
                    saw_mismatch = True
                else:
                    ep_ids = _clean_ids({"tmdb": tmdb_ep.get("id")}) if tmdb_ep.get("id") is not None else {}
                    existing_ep_ids = _clean_ids(media.ids) if media.ids_scope != "show" else {}
                    if (
                        existing_ep_ids
                        and ep_ids
                        and conflicting_ids(
                            match_identity("episode", existing_ep_ids, media.title, None),
                            match_identity("episode", ep_ids, tmdb_ep.get("name"), None),
                        )
                    ):
                        saw_mismatch = True
                    else:
                        runtime_ms = _safe_runtime_ms(tmdb_ep.get("runtime"))
                        if runtime_ms is not None:
                            return RuntimeResolution(
                                runtime_ms,
                                "tmdb_detail",
                                "tmdb_detail_runtime",
                                enriched_ids=ep_ids,
                                enriched_show_ids=dict(show_ids),
                            )

        if saw_mismatch:
            return RuntimeResolution(None, "unavailable", "runtime_identity_mismatch")
        if saw_error:
            return RuntimeResolution(None, "unavailable", "runtime_lookup_failed")
        return RuntimeResolution(None, "unavailable", "runtime_unavailable")
