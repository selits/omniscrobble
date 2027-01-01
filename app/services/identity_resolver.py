"""Shared canonical media identity resolution with bounded caching and coalescing."""

from __future__ import annotations

import asyncio
import logging
from collections import OrderedDict
from typing import Any

from app.clocks import Clock, resolve_clock
from app.media_identity import (
    CATALOG_PROVIDERS,
    identifier,
    mapping,
    normalize_plex_rating_key,
    normalize_plex_uuid,
    normalize_release_title,
    provider_identifier,
    title_key,
)
from app.plex_parser import ParsedMedia

logger = logging.getLogger("omniscrobble.identity_resolver")

_DEFAULT_TIMEOUT_SECONDS = 2.5
_DEFAULT_CACHE_TTL_SECONDS = 300.0
_DEFAULT_CACHE_MAX_SIZE = 256


def _has_canonical_ids(ids: object) -> bool:
    raw = mapping(ids)
    for key in CATALOG_PROVIDERS:
        if provider_identifier(key, raw.get(key)):
            return True
    return False


def _ids_for_media(media: ParsedMedia) -> dict[str, Any]:
    if media.media_type == "episode":
        return dict(media.show_ids or media.ids or {})
    return dict(media.ids or {})


def _server_instance_from_media(media: ParsedMedia) -> str | None:
    raw = mapping(media.raw_payload)
    if media.server_type == "plex":
        return normalize_plex_uuid(mapping(raw.get("Server")).get("uuid"))
    return identifier(raw.get("ServerId") or mapping(raw.get("Server")).get("Id"))


def _copy_with_provenance(
    media: ParsedMedia,
    *,
    updates: dict[str, Any] | None = None,
    identity_state: str,
    identity_source: str,
    raw_observed_title: str | None = None,
) -> ParsedMedia:
    updated = media.model_copy(update=updates) if updates else media.model_copy()
    updated._identity_state = identity_state
    updated._identity_source = identity_source
    updated._raw_observed_title = raw_observed_title or media._raw_observed_title or media.title
    return updated


class MediaIdentityResolver:
    """Resolve canonical media identity without stalling the webhook hot path.

    Precedence:
    1. Local MatchOverrideManager (zero network; handled before calling or passed in).
    2. Existing verified external IDs on ``ParsedMedia`` (zero network).
    3. Authenticated source-server metadata lookup by native ``ratingKey``
       when IDs are missing or the title appears release-formatted.
    4. Bounded catalog search fallback (e.g., Trakt search) requiring an
       unambiguous exact normalized-title + year + type match.
    """

    def __init__(
        self,
        *,
        plex_client: Any = None,
        trakt_client: Any = None,
        clock: Clock | None = None,
        timeout_seconds: float = _DEFAULT_TIMEOUT_SECONDS,
        cache_ttl_seconds: float = _DEFAULT_CACHE_TTL_SECONDS,
        cache_max_size: int = _DEFAULT_CACHE_MAX_SIZE,
    ) -> None:
        self.plex_client = plex_client
        self.trakt_client = trakt_client
        self._clock = resolve_clock(clock)
        self.timeout_seconds = max(0.1, float(timeout_seconds))
        self.cache_ttl_seconds = max(1.0, float(cache_ttl_seconds))
        self.cache_max_size = max(8, int(cache_max_size))
        self._cache: OrderedDict[tuple[Any, ...], tuple[float, dict[str, Any]]] = OrderedDict()
        self._inflight: dict[tuple[Any, ...], asyncio.Future[dict[str, Any] | None]] = {}

    def _cache_get(self, key: tuple[Any, ...]) -> dict[str, Any] | None:
        now = self._clock()
        entry = self._cache.get(key)
        if entry is None:
            return None
        expires_at, value = entry
        if expires_at <= now:
            self._cache.pop(key, None)
            return None
        self._cache.move_to_end(key)
        return dict(value)

    def _cache_set(self, key: tuple[Any, ...], value: dict[str, Any]) -> None:
        now = self._clock()
        self._cache[key] = (now + self.cache_ttl_seconds, dict(value))
        self._cache.move_to_end(key)
        while len(self._cache) > self.cache_max_size:
            self._cache.popitem(last=False)

    async def _coalesced_lookup(self, key: tuple[Any, ...], coro_factory: Any) -> dict[str, Any] | None:
        cached = self._cache_get(key)
        if cached is not None:
            return cached
        existing = self._inflight.get(key)
        if existing is not None:
            shared = await asyncio.shield(existing)
            return dict(shared) if isinstance(shared, dict) else None
        loop = asyncio.get_running_loop()
        future: asyncio.Future[dict[str, Any] | None] = loop.create_future()
        self._inflight[key] = future
        try:
            async with asyncio.timeout(self.timeout_seconds):
                result = await coro_factory()
            if result is not None and result.get("status") != "unresolved":
                self._cache_set(key, result)
            if not future.done():
                future.set_result(result)
            return dict(result) if isinstance(result, dict) else None
        except Exception as exc:
            logger.debug("Identity lookup failed for %s: %s", key[0] if key else "unknown", exc)
            if not future.done():
                future.set_result(None)
            return None
        finally:
            if not future.done():
                future.set_result(None)
            self._inflight.pop(key, None)

    async def resolve(
        self, media: ParsedMedia, *, override_applied: bool = False, always_lookup: bool = False
    ) -> ParsedMedia:
        """Return ``media`` enriched with verified canonical identity and provenance."""
        raw_title = media._raw_observed_title or media.title
        if override_applied:
            return _copy_with_provenance(
                media,
                identity_state="repaired",
                identity_source="match_override",
                raw_observed_title=raw_title,
            )

        if media.media_type not in {"movie", "episode"}:
            return media

        existing_ids = _ids_for_media(media)
        lookup_raw = media.show_title if media.media_type == "episode" else media.title
        lookup_year = media.show_year if media.media_type == "episode" else media.year
        candidate_title, candidate_year, is_release_title = normalize_release_title(lookup_raw or "", lookup_year)

        # Step 2: Existing verified external IDs on ParsedMedia (zero network).
        if _has_canonical_ids(existing_ids) and not is_release_title:
            return _copy_with_provenance(
                media,
                identity_state="verified",
                identity_source="webhook_ids",
                raw_observed_title=raw_title,
            )

        # Step 3: Authenticated source-server metadata lookup by native ratingKey.
        # On the webhook hot path, only fire for release-style titles (or when always_lookup=True)
        # so clean titles do not add extra HTTP round-trips to every playback event.
        server_instance = _server_instance_from_media(media)
        rating_key = normalize_plex_rating_key(media.rating_key) if media.server_type == "plex" else None
        if (
            (is_release_title or always_lookup)
            and media.server_type == "plex"
            and rating_key
            and self.plex_client is not None
            and hasattr(self.plex_client, "is_configured")
            and self.plex_client.is_configured()
            and hasattr(self.plex_client, "get_item_metadata")
            and (not _has_canonical_ids(existing_ids) or is_release_title)
        ):
            cache_key = ("plex_meta", server_instance or "default", media.media_type, rating_key)
            meta = await self._coalesced_lookup(
                cache_key, lambda: self._fetch_plex_metadata(rating_key, server_instance)
            )
            if meta is not None and meta.get("media_type") == media.media_type:
                meta_ids = mapping(meta.get("ids"))
                updates: dict[str, Any] = {}
                if media.media_type == "movie":
                    if _has_canonical_ids(meta_ids):
                        updates["ids"] = dict(meta_ids)
                    meta_title = meta.get("title")
                    if isinstance(meta_title, str) and meta_title.strip():
                        _, _, meta_is_release = normalize_release_title(meta_title, meta.get("year"))
                        if not meta_is_release:
                            updates["title"] = meta_title.strip()
                    if meta.get("year") is not None and media.year is None:
                        updates["year"] = int(meta["year"])
                elif media.media_type == "episode":
                    if _has_canonical_ids(meta_ids):
                        updates["ids"] = dict(meta_ids)
                        updates["ids_scope"] = "episode"
                    meta_show_title = meta.get("show_title")
                    if isinstance(meta_show_title, str) and meta_show_title.strip():
                        if not media.show_title or is_release_title:
                            _, _, meta_show_is_release = normalize_release_title(meta_show_title, meta.get("show_year"))
                            if not meta_show_is_release:
                                updates["show_title"] = meta_show_title.strip()
                    if meta.get("show_year") is not None and media.show_year is None:
                        updates["show_year"] = int(meta["show_year"])
                if updates:
                    resolved = _copy_with_provenance(
                        media,
                        updates=updates,
                        identity_state="verified"
                        if _has_canonical_ids(updates.get("ids", existing_ids))
                        else "unresolved",
                        identity_source="plex_api",
                        raw_observed_title=raw_title,
                    )
                    if _has_canonical_ids(_ids_for_media(resolved)):
                        return resolved
                    media = resolved

        # If webhook already had canonical IDs even with a release-style title, preserve them.
        if _has_canonical_ids(existing_ids):
            return _copy_with_provenance(
                media,
                identity_state="verified",
                identity_source=media._identity_source or "webhook_ids",
                raw_observed_title=raw_title,
            )

        # Step 4: Bounded catalog search fallback (only for release-style titles or explicit repair lookup).
        # Normal clean titles without external IDs must not trigger extra Trakt search traffic on every webhook.
        search_title = candidate_title if is_release_title else (lookup_raw or "").strip()
        search_year = candidate_year if candidate_year is not None else lookup_year
        if (
            is_release_title
            and search_title
            and search_year is not None
            and self.trakt_client is not None
            and hasattr(self.trakt_client, "is_authenticated")
            and self.trakt_client.is_authenticated()
        ):
            norm_search = title_key(search_title)
            search_key = ("trakt_search", media.media_type, norm_search, search_year)
            search_outcome = await self._coalesced_lookup(
                search_key, lambda: self._search_trakt_unambiguous(media.media_type, search_title, search_year)
            )
            if search_outcome is not None:
                status = search_outcome.get("status")
                if status == "matched":
                    match_ids = dict(mapping(search_outcome.get("ids")))
                    match_title = str(search_outcome.get("title") or "").strip()
                    match_year = search_outcome.get("year")
                    updates = {}
                    if media.media_type == "movie":
                        if match_ids:
                            updates["ids"] = match_ids
                        if match_title:
                            updates["title"] = match_title
                        if match_year is not None:
                            updates["year"] = int(match_year)
                    else:
                        if match_ids:
                            updates["show_ids"] = match_ids
                        if match_title:
                            updates["show_title"] = match_title
                        if match_year is not None:
                            updates["show_year"] = int(match_year)
                    return _copy_with_provenance(
                        media,
                        updates=updates,
                        identity_state="verified",
                        identity_source="trakt_search",
                        raw_observed_title=raw_title,
                    )
                if status == "ambiguous":
                    return _copy_with_provenance(
                        media,
                        identity_state="ambiguous",
                        identity_source="trakt_search",
                        raw_observed_title=raw_title,
                    )

        return _copy_with_provenance(
            media,
            identity_state="unresolved",
            identity_source=media._identity_source or "webhook",
            raw_observed_title=raw_title,
        )

    async def _fetch_plex_metadata(self, rating_key: str, expected_server_id: str | None) -> dict[str, Any] | None:
        server_id, meta = await self.plex_client.get_item_metadata(rating_key)
        if expected_server_id and normalize_plex_uuid(server_id) != expected_server_id:
            logger.debug("Ignoring Plex metadata from mismatched server instance")
            return None
        return dict(meta) if isinstance(meta, dict) else None

    async def _search_trakt_unambiguous(self, media_type: str, title: str, year: int) -> dict[str, Any]:
        search_fn = self.trakt_client.search_movie if media_type == "movie" else self.trakt_client.search_show
        rows = await search_fn(title, year=year)
        if not isinstance(rows, list) or not rows:
            return {"status": "unresolved"}
        expected_key = "movie" if media_type == "movie" else "show"
        target_title = title_key(title)
        exact_matches: list[dict[str, Any]] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            item = row.get(expected_key)
            if not isinstance(item, dict):
                continue
            item_year = item.get("year")
            if item_year != year:
                continue
            item_title = str(item.get("title") or "").strip()
            # Compare case-insensitively on alphanumeric tokens so ":" vs space matches cleanly.
            if _loose_title_key(item_title) == _loose_title_key(target_title):
                exact_matches.append(item)
        if len(exact_matches) == 1:
            winner = exact_matches[0]
            return {
                "status": "matched",
                "title": str(winner.get("title") or "").strip(),
                "year": winner.get("year"),
                "ids": dict(mapping(winner.get("ids"))),
            }
        if len(exact_matches) > 1:
            return {"status": "ambiguous"}
        return {"status": "unresolved"}


def _loose_title_key(value: str) -> str:
    return " ".join("".join(ch.casefold() if ch.isalnum() else " " for ch in value).split())
