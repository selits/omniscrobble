"""Intelligent anime detection, title normalization, and ID resolution service.

Determines whether media is anime via metadata heuristics, provider IDs, or
AniList GraphQL searches, resolving unified AniList and MyAnimeList IDs with
persistent caching.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

from app.clients.anilist_client import AniListClient
from app.clients.mal_client import MyAnimeListClient
from app.config import Config
from app.media_identity import positive_number, split_release_year, title_key
from app.plex_parser import ParsedMedia
from app.services.atomic_writer import atomic_write_json
from app.transports import TransportFactory

if TYPE_CHECKING:
    from app.services.match_override_manager import MatchOverrideManager
    from app.services.settings_manager import SettingsManager

logger = logging.getLogger("omniscrobble.anime_resolver")

_BRACKET_TAGS_RE = re.compile(r"\[.*?\]")
_PAREN_TAGS_RE = re.compile(r"\(.*?\)")
_WHITESPACE_RE = re.compile(r"\s+")


class AnimeResolver:
    """Detects anime and resolves AniList and MyAnimeList identifiers."""

    def __init__(
        self,
        config: type[Config] = Config,
        anilist_client: Optional[AniListClient] = None,
        mal_client: Optional[MyAnimeListClient] = None,
        cache_file: Optional[Path] = None,
        *,
        transport_factory: TransportFactory | None = None,
        match_override_mgr: Optional[MatchOverrideManager] = None,
        settings: Optional[SettingsManager] = None,
    ) -> None:
        self._transport_factory = transport_factory
        self.config = config
        self.anilist = anilist_client or AniListClient(config=config, transport_factory=self._transport_factory)
        self.mal = mal_client or MyAnimeListClient(config=config, transport_factory=self._transport_factory)
        self.cache_file = cache_file or config.ANIME_CACHE_FILE
        self.match_override_mgr = match_override_mgr
        self.settings = settings
        self._cache: dict[str, Any] = {}
        self.load_cache()

    def load_cache(self) -> None:
        """Load resolved anime metadata cache from disk."""
        if not self.cache_file.exists():
            return
        try:
            with open(self.cache_file, "r", encoding="utf-8") as f:
                self._cache = json.load(f)
            logger.debug("Loaded %d items from anime cache.", len(self._cache))
        except Exception as e:
            logger.error("Failed to load anime cache from %s: %s", self.cache_file, e)

    def save_cache(self) -> None:
        """Persist anime metadata cache to disk."""
        try:
            atomic_write_json(self.cache_file, self._cache)
        except Exception as e:
            logger.error("Failed to save anime cache: %s", e)

    @staticmethod
    def clean_title(title: str) -> str:
        """Normalize title by removing release tags, brackets, and extra whitespace."""
        if not title:
            return ""
        # Remove release tags like [1080p], [Dual Audio], (2024), etc.
        cleaned = _BRACKET_TAGS_RE.sub("", title)
        cleaned = _PAREN_TAGS_RE.sub("", cleaned)
        cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()
        return cleaned

    def is_explicit_anime(self, media: ParsedMedia) -> bool:
        """Check if media is explicitly marked as anime through IDs, libraries, or GUIDs."""
        # 1. Direct IDs (check show_ids as well so show-scoped episode overrides work)
        if any(k in media.ids or k in media.show_ids for k in ("anilist", "mal", "anidb")):
            return True

        # 2. Library Section
        lib = (media.library_section_title or "").lower()
        if any(term in lib for term in ("anime", "donghua", "animation")):
            return True

        # 3. Plex Agent / GUID
        raw_meta = media.raw_payload.get("Metadata", {}) if isinstance(media.raw_payload, dict) else {}
        guid = str(raw_meta.get("guid") or "").lower()
        if any(agent in guid for agent in ("hama", "anidb", "anilist", "myanimelist")):
            return True

        return False

    async def resolve(self, media: ParsedMedia) -> Optional[dict[str, Any]]:
        """Resolve anime metadata, returning AniList & MAL identifiers if matched.

        Returns None if media is determined not to be anime.
        """
        has_anime_ids = any(positive_number(media.ids.get(k) or media.show_ids.get(k)) for k in ("anilist", "mal"))
        if self.match_override_mgr is not None and not has_anime_ids:
            media, _ = self.match_override_mgr.apply_to_media(media, record_hit=False)
        title = media.show_title or media.title
        release_year = media.show_year if media.media_type == "episode" else (media.show_year or media.year)
        search_title, year = split_release_year(title, release_year)
        clean_t = self.clean_title(search_title)
        anilist_id = positive_number(media.ids.get("anilist")) or positive_number(media.show_ids.get("anilist"))
        mal_id = positive_number(media.ids.get("mal")) or positive_number(media.show_ids.get("mal"))
        if not clean_t and not anilist_id:
            return None

        # Cache validated searches separately from earlier unverified matches.
        # Explicit IDs have their own entries and cannot inherit a name match.
        cache_key = (
            f"ids:anilist={anilist_id or ''}:mal={mal_id or ''}"
            if any((anilist_id, mal_id))
            else f"release:{title_key(clean_t)}:{year or ''}"
        )
        entry = self._cache.get(cache_key)
        episode_number = positive_number(media.episode) or 1
        if entry is not None:
            if not entry.get("is_anime"):
                return None
            if anilist_id or mal_id or year is not None:
                return {
                    "is_anime": True,
                    "title": entry.get("title", clean_t),
                    "anilist_id": entry.get("anilist_id"),
                    "mal_id": entry.get("mal_id"),
                    "format": entry.get("format"),
                    "episodes": entry.get("episodes"),
                    "episode_number": episode_number,
                    "source": "cache",
                }

        if anilist_id:
            # We already have the AniList ID directly
            media_info = await self.anilist.get_media_by_id(int(anilist_id))
            resolved = {
                "is_anime": True,
                "title": (media_info.get("title_preferred") if media_info else clean_t),
                "anilist_id": int(anilist_id),
                "mal_id": mal_id or (media_info.get("idMal") if media_info else None),
                "format": media_info.get("format") if media_info else None,
                "episodes": media_info.get("episodes") if media_info else None,
                "episode_number": episode_number,
                "source": "direct_id",
            }
            self._cache[cache_key] = {
                "is_anime": True,
                "anilist_id": resolved["anilist_id"],
                "mal_id": resolved["mal_id"],
                "title": resolved["title"],
                "format": resolved["format"],
                "episodes": resolved["episodes"],
            }
            self.save_cache()
            return resolved

        # 3. Query AniList Search if explicit anime or auto-detection enabled
        auto_detect = (
            self.settings.get_anime_auto_detect() if self.settings is not None else self.config.ANIME_AUTO_DETECT
        )
        if self.is_explicit_anime(media) or auto_detect:
            search_res = await self.anilist.search_anime(clean_t, year=year)
            if search_res and self._matches_anime_search(search_res, clean_t, year, mal_id):
                resolved = {
                    "is_anime": True,
                    "title": search_res.get("title_preferred") or clean_t,
                    "anilist_id": search_res.get("id"),
                    "mal_id": search_res.get("idMal") or mal_id,
                    "format": search_res.get("format"),
                    "episodes": search_res.get("episodes"),
                    "episode_number": episode_number,
                    "source": "anilist_search",
                }
                self._cache[cache_key] = {
                    "is_anime": True,
                    "anilist_id": resolved["anilist_id"],
                    "mal_id": resolved["mal_id"],
                    "title": resolved["title"],
                    "format": resolved["format"],
                    "episodes": resolved["episodes"],
                }
                self.save_cache()
                logger.info(
                    "Anime resolved: '%s' -> AniList ID: %s, MAL ID: %s",
                    clean_t,
                    resolved["anilist_id"],
                    resolved["mal_id"],
                )
                return resolved

        # 4. Not an anime or no match found -> store negative result to avoid redundant searches
        self._cache[cache_key] = {"is_anime": False}
        self.save_cache()
        return None

    @classmethod
    def _matches_anime_search(cls, result: dict[str, Any], title: str, year: int | None, mal_id: int | None) -> bool:
        if mal_id is not None:
            return positive_number(result.get("idMal")) == mal_id
        if year is None or positive_number(result.get("year"), minimum=1000) != year:
            return False
        names = (result.get(key) for key in ("title_preferred", "title_romaji", "title_english", "title_native"))
        return any(title_key(cls.clean_title(name)) == title_key(title) for name in names if isinstance(name, str))
