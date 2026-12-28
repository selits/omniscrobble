"""Keep-Safe exclusion sync applying a Plex label to shows on a designated tracker list."""

from __future__ import annotations

import logging
import re
from typing import Any

from app.config import Config
from app.services.list_sources import ALLOWED_SOURCE_TYPES, fetch_mdblist_json
from app.services.log_manager import sanitize_credentials
from app.transports import TransportFactory

logger = logging.getLogger("omniscrobble.keep_safe_sync")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


def _norm_title(title: str | None) -> str:
    return _NON_ALNUM_RE.sub(" ", str(title or "").lower()).strip()


def _extract_item_ids(raw: dict[str, Any]) -> dict[str, str]:
    raw_ids = raw.get("ids")
    ids_source: dict[str, Any] = raw_ids if isinstance(raw_ids, dict) else raw
    result: dict[str, str] = {}
    for key in ("tvdb", "tmdb", "imdb"):
        val = ids_source.get(key)
        if val is None or val == "":
            val = raw.get(f"{key}_id")
        if val is not None and str(val).strip():
            result[key] = str(val).strip().lower()
    return result


def _item_matches_show(show: dict[str, Any], protected: list[dict[str, Any]]) -> bool:
    show_ids = _extract_item_ids(show)
    show_title = _norm_title(show.get("title"))
    show_year = show.get("year")
    for entry in protected:
        entry_ids = entry["ids"]
        for key in ("tvdb", "tmdb", "imdb"):
            if key in show_ids and key in entry_ids and show_ids[key] == entry_ids[key]:
                return True
        if show_title and entry["norm_title"] and show_title == entry["norm_title"]:
            entry_year = entry["year"]
            if show_year is None or entry_year is None or int(show_year) == int(entry_year):
                return True
    return False


class KeepSafeSyncManager:
    """Syncs a protected show list from Trakt, Simkl, or MDBList onto a Plex label."""

    def __init__(
        self,
        config: type[Config] = Config,
        *,
        plex_client: Any = None,
        trakt_client: Any = None,
        simkl_client: Any = None,
        transport_factory: TransportFactory | None = None,
        settings_mgr: Any = None,
    ) -> None:
        self.config = config
        self.plex_client = plex_client
        self.trakt_client = trakt_client
        self.simkl_client = simkl_client
        self._transport_factory = transport_factory
        self.settings_mgr = settings_mgr

    def _effective_settings(self) -> dict[str, Any]:
        if self.settings_mgr is not None and hasattr(self.settings_mgr, "get_keep_safe_settings"):
            result = self.settings_mgr.get_keep_safe_settings()
            if isinstance(result, dict):
                return result
        return {
            "enabled": bool(getattr(self.config, "KEEP_SAFE_ENABLED", False)),
            "label": str(getattr(self.config, "KEEP_SAFE_LABEL", "keep") or "keep").strip() or "keep",
            "source_type": str(getattr(self.config, "KEEP_SAFE_SOURCE_TYPE", "") or "").strip().lower(),
            "list_slug": str(getattr(self.config, "KEEP_SAFE_LIST_SLUG", "") or "").strip(),
            "list_username": str(getattr(self.config, "KEEP_SAFE_LIST_USERNAME", "") or "").strip(),
            "mdblist_url": str(getattr(self.config, "KEEP_SAFE_MDBLIST_URL", "") or "").strip(),
            "sync_time": str(getattr(self.config, "KEEP_SAFE_SYNC_TIME", "02:45") or "02:45").strip() or "02:45",
            "sync_timezone": str(getattr(self.config, "KEEP_SAFE_SYNC_TIMEZONE", "UTC") or "UTC").strip() or "UTC",
        }

    def is_enabled(self) -> bool:
        return bool(self._effective_settings().get("enabled", False))

    async def _fetch_protected_shows(self) -> list[dict[str, Any]]:
        settings = self._effective_settings()
        source_type = str(settings.get("source_type") or "").strip().lower()
        if source_type not in ALLOWED_SOURCE_TYPES:
            raise ValueError(f"Unsupported KEEP_SAFE_SOURCE_TYPE: '{source_type}'")
        raw_items: list[dict[str, Any]] = []
        if source_type == "trakt_list":
            slug = str(settings.get("list_slug") or "").strip()
            owner = str(settings.get("list_username") or "").strip() or "me"
            if not slug:
                raise ValueError("KEEP_SAFE_LIST_SLUG is required for trakt_list.")
            if self.trakt_client is None:
                raise RuntimeError("Trakt client is unavailable.")
            raw_items = list(await self.trakt_client.get_list_items(slug, "shows", username=owner))
        elif source_type == "trakt_watchlist":
            if self.trakt_client is None:
                raise RuntimeError("Trakt client is unavailable.")
            raw_items = list(await self.trakt_client.get_watchlist("shows"))
        elif source_type == "simkl_watchlist":
            if self.simkl_client is None:
                raise RuntimeError("Simkl client is unavailable.")
            raw_items = list(await self.simkl_client.get_watchlist("shows"))
        elif source_type == "mdblist_url":
            url = str(settings.get("mdblist_url") or "").strip()
            if not url:
                raise ValueError("KEEP_SAFE_MDBLIST_URL is required for mdblist_url.")
            fetched = await fetch_mdblist_json(url, transport_factory=self._transport_factory)
            raw_items = [item for item in fetched if str(item.get("media_type") or "").lower() == "show"]

        normalized: list[dict[str, Any]] = []
        for entry in raw_items:
            raw_show = entry.get("show")
            payload: dict[str, Any] = raw_show if isinstance(raw_show, dict) else entry
            title = str(payload.get("title") or "").strip()
            year = payload.get("year")
            try:
                year_int = int(year) if year is not None and not isinstance(year, bool) else None
            except (TypeError, ValueError):
                year_int = None
            ids = _extract_item_ids(payload)
            if not title and not ids:
                continue
            normalized.append({"title": title, "norm_title": _norm_title(title), "year": year_int, "ids": ids})
        return normalized

    async def run_sync(self, *, allow_empty_removal: bool = False) -> dict[str, Any]:
        """Apply the keep-safe Plex label to listed shows and safely remove stale ones."""
        if self.plex_client is None or not self.plex_client.is_configured():
            return {"status": "skipped", "reason": "Plex client is not configured."}
        label = str(self._effective_settings().get("label") or "keep").strip() or "keep"
        label_lower = label.lower()
        try:
            protected = await self._fetch_protected_shows()
        except Exception as exc:
            safe_exc = sanitize_credentials(str(exc))
            logger.warning("Keep-safe sync aborted on list fetch error (no labels removed): %s", safe_exc)
            return {"status": "aborted", "reason": f"List fetch failed: {safe_exc}", "added": 0, "removed": 0}

        if not protected and not allow_empty_removal:
            logger.warning("Keep-safe sync aborted on empty tracker list to avoid stripping '%s' labels.", label)
            return {"status": "aborted", "reason": "Tracker list returned empty.", "added": 0, "removed": 0}

        sections = await self.plex_client.get_library_sections()
        show_sections = [s for s in sections if str(s.get("type") or "").lower() == "show"]
        added = 0
        removed = 0
        errors = 0
        matched = 0

        for section in show_sections:
            section_key = str(section.get("key") or "")
            if not section_key:
                continue
            shows = await self.plex_client.get_shows(section_key)
            for show in shows:
                rating_key = str(show.get("rating_key") or "")
                existing_labels = [str(lbl).strip() for lbl in show.get("labels", []) if str(lbl).strip()]
                has_label = any(lbl.lower() == label_lower for lbl in existing_labels)
                is_protected = _item_matches_show(show, protected) if protected else False
                if is_protected:
                    matched += 1
                    if not has_label:
                        next_labels = [*existing_labels, label]
                        if await self.plex_client.update_show_labels(section_key, rating_key, next_labels):
                            added += 1
                        else:
                            errors += 1
                elif has_label:
                    next_labels = [lbl for lbl in existing_labels if lbl.lower() != label_lower]
                    removed_tags = [lbl for lbl in existing_labels if lbl.lower() == label_lower]
                    update_kwargs: dict[str, Any] = {"removed_labels": removed_tags} if not next_labels else {}
                    if await self.plex_client.update_show_labels(section_key, rating_key, next_labels, **update_kwargs):
                        removed += 1
                    else:
                        errors += 1

        return {
            "status": "ok" if errors == 0 else "partial",
            "label": label,
            "list_count": len(protected),
            "matched": matched,
            "added": added,
            "removed": removed,
            "errors": errors,
        }
