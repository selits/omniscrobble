"""Persistent catalog match override memory for shows and movies."""

from __future__ import annotations

import json
import logging
import shutil
import threading
import unicodedata
import uuid
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from app.clocks import Clock, resolve_clock
from app.media_identity import normalize_plex_rating_key, title_key
from app.plex_parser import ParsedMedia
from app.services.atomic_writer import atomic_write_json
from app.services.persistence_guard import persisted_mutation

logger = logging.getLogger("omniscrobble.match_override_manager")


class MatchOverrideError(ValueError):
    """Invalid match override operation or persisted document."""


def _normalize_title(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    key = title_key(value)
    return key if key else value.strip().lower()


def _clean_text(value: Any, limit: int, label: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        if allow_empty and value is None:
            return ""
        raise MatchOverrideError(f"{label} must be text")
    text = value.strip()
    if (not text and not allow_empty) or len(text) > limit or any(unicodedata.category(ch) == "Cc" for ch in text):
        if allow_empty and not text:
            return ""
        raise MatchOverrideError(f"{label} must contain 1 to {limit} characters")
    return text


def _clean_year(value: Any, label: str) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise MatchOverrideError(f"{label} must be a year between 1800 and 2200")
    try:
        year = int(value)
    except (TypeError, ValueError) as exc:
        raise MatchOverrideError(f"{label} must be a year between 1800 and 2200") from exc
    if year < 1800 or year > 2200:
        raise MatchOverrideError(f"{label} must be a year between 1800 and 2200")
    return year


def _extract_show_rating_key(media: ParsedMedia) -> str | None:
    raw = media.raw_payload if isinstance(media.raw_payload, dict) else {}
    meta = raw.get("Metadata")
    if isinstance(meta, dict):
        grandparent = meta.get("grandparentRatingKey")
        if grandparent is not None and str(grandparent).strip():
            return normalize_plex_rating_key(grandparent) or str(grandparent).strip()
    item = raw.get("Item")
    if isinstance(item, dict):
        series_id = item.get("SeriesId")
        if series_id is not None and str(series_id).strip():
            return str(series_id).strip()
    return None


class MatchOverrideManager:
    """Thread-safe persistent store of canonical catalog ID and title overrides."""

    VERSION = 1
    MAX_OVERRIDES = 2000
    MAX_TITLE = 300
    MAX_NOTES = 500
    ALLOWED_ID_KEYS: tuple[str, ...] = ("imdb", "tmdb", "tvdb", "anilist", "mal")
    ALLOWED_SERVERS: tuple[str, ...] = ("any", "plex", "jellyfin", "emby", "tautulli")
    ALLOWED_MEDIA_TYPES: tuple[str, ...] = ("episode", "movie")
    ALLOWED_ID_SCOPES: tuple[str, ...] = ("show", "auto", "episode")
    _INT_ID_KEYS: frozenset[str] = frozenset({"tmdb", "tvdb", "anilist", "mal"})

    def __init__(self, file_path: Path, *, clock: Clock | None = None) -> None:
        self._clock = resolve_clock(clock)
        self._lock = threading.RLock()
        self.file_path = Path(file_path)
        self._future_schema_version: int | None = None
        self._document: dict[str, Any] = self._load()

    def _now(self) -> str:
        return datetime.fromtimestamp(self._clock(), timezone.utc).isoformat()

    @staticmethod
    def _id() -> str:
        return str(uuid.uuid4())

    def _load(self) -> dict[str, Any]:
        self._future_schema_version = None
        if not self.file_path.exists():
            return {"version": self.VERSION, "overrides": []}
        try:
            value = json.loads(self.file_path.read_text(encoding="utf-8"))
            version = value.get("version", 0) if isinstance(value, dict) else None
            if type(version) is int and version > self.VERSION:
                self._future_schema_version = version
            return self._validate_document(value)
        except (json.JSONDecodeError, MatchOverrideError, OSError) as exc:
            timestamp = datetime.fromtimestamp(self._clock(), timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            backup_path = self.file_path.with_name(f"{self.file_path.name}.invalid-{timestamp}")
            try:
                shutil.copy2(self.file_path, backup_path)
                logger.error("Invalid match overrides data was preserved at %s: %s", backup_path, exc)
            except OSError as backup_error:
                logger.error("Could not preserve invalid match overrides data at %s: %s", self.file_path, backup_error)
            return {"version": self.VERSION, "overrides": []}

    def reload(self) -> None:
        """Reload overrides from disk under lock (used after backup restore)."""
        with self._lock:
            self._document = self._load()

    def _save(self) -> None:
        atomic_write_json(self.file_path, self._document)

    @classmethod
    def _clean_media_type(cls, value: Any) -> str:
        raw = str(value or "").strip().lower()
        if raw == "show":
            raw = "episode"
        if raw not in cls.ALLOWED_MEDIA_TYPES:
            raise MatchOverrideError("media_type must be 'episode' or 'movie'")
        return raw

    @classmethod
    def _clean_server_type(cls, value: Any) -> str:
        raw = str(value or "any").strip().lower()
        if raw not in cls.ALLOWED_SERVERS:
            raise MatchOverrideError("server_type must be one of: any, plex, jellyfin, emby")
        return raw

    @classmethod
    def _clean_ids(cls, raw: Any) -> dict[str, str | int]:
        if raw is None:
            return {}
        if not isinstance(raw, dict):
            raise MatchOverrideError("ids must be an object")
        cleaned: dict[str, str | int] = {}
        for key in cls.ALLOWED_ID_KEYS:
            value = raw.get(key)
            if value is None or isinstance(value, bool):
                continue
            text = str(value).strip()
            if not text:
                continue
            if len(text) > 40 or any(unicodedata.category(ch) == "Cc" for ch in text):
                raise MatchOverrideError(f"Invalid {key} identifier")
            if key in cls._INT_ID_KEYS and text.isascii() and text.isdigit():
                cleaned[key] = int(text)
            elif key == "imdb":
                cleaned[key] = text.lower()
            else:
                cleaned[key] = text
        return cleaned

    @classmethod
    def _clean_ids_scope(cls, value: Any, media_type: str) -> str:
        if value is None or str(value).strip() == "":
            return "show" if media_type == "episode" else "auto"
        raw = str(value).strip().lower()
        if raw not in cls.ALLOWED_ID_SCOPES:
            raise MatchOverrideError("ids_scope must be one of: show, auto, episode")
        return raw

    def _validate_entry(self, raw: Any) -> dict[str, Any]:
        if not isinstance(raw, dict):
            raise MatchOverrideError("Each override must be an object")
        media_type = self._clean_media_type(raw.get("media_type"))
        server_type = self._clean_server_type(raw.get("server_type", "any"))
        match_title = _clean_text(raw.get("match_title"), self.MAX_TITLE, "match_title")
        normalized_title = _normalize_title(match_title)
        match_year = _clean_year(raw.get("match_year"), "match_year")
        raw_rating_key = raw.get("show_rating_key")
        show_rating_key = (
            _clean_text(str(raw_rating_key), 120, "show_rating_key")
            if raw_rating_key is not None and str(raw_rating_key).strip()
            else None
        )
        ids = self._clean_ids(raw.get("ids"))
        ids_scope = self._clean_ids_scope(raw.get("ids_scope"), media_type)
        override_title = (
            _clean_text(raw.get("override_title"), self.MAX_TITLE, "override_title")
            if raw.get("override_title") is not None and str(raw.get("override_title")).strip()
            else None
        )
        override_show_year = _clean_year(raw.get("override_show_year"), "override_show_year")
        override_year = _clean_year(raw.get("override_year"), "override_year")
        notes = _clean_text(raw.get("notes", ""), self.MAX_NOTES, "notes", allow_empty=True)
        if not ids and override_title is None and override_show_year is None and override_year is None:
            raise MatchOverrideError(
                "Override must specify at least one canonical ID, override_title, override_show_year, or override_year"
            )
        hit_count_raw = raw.get("hit_count", 0)
        hit_count = (
            hit_count_raw
            if isinstance(hit_count_raw, int) and not isinstance(hit_count_raw, bool) and hit_count_raw >= 0
            else 0
        )
        last_applied_at = raw.get("last_applied_at")
        if last_applied_at is not None and not isinstance(last_applied_at, str):
            last_applied_at = None
        now = self._now()
        created_at = raw.get("created_at") if isinstance(raw.get("created_at"), str) and raw.get("created_at") else now
        updated_at = raw.get("updated_at") if isinstance(raw.get("updated_at"), str) and raw.get("updated_at") else now
        override_id = (
            _clean_text(raw.get("id"), 64, "id")
            if isinstance(raw.get("id"), str) and raw.get("id", "").strip()
            else self._id()
        )
        return {
            "id": override_id,
            "media_type": media_type,
            "server_type": server_type,
            "match_title": match_title,
            "normalized_title": normalized_title,
            "match_year": match_year,
            "show_rating_key": show_rating_key,
            "ids": ids,
            "ids_scope": ids_scope,
            "override_title": override_title,
            "override_show_year": override_show_year,
            "override_year": override_year,
            "notes": notes,
            "hit_count": hit_count,
            "last_applied_at": last_applied_at,
            "created_at": created_at,
            "updated_at": updated_at,
        }

    def _validate_document(self, value: Any) -> dict[str, Any]:
        if (
            not isinstance(value, dict)
            or type(value.get("version")) is not int
            or value.get("version") != self.VERSION
            or not isinstance(value.get("overrides"), list)
        ):
            raise MatchOverrideError("Unsupported match overrides document")
        if len(value["overrides"]) > self.MAX_OVERRIDES:
            raise MatchOverrideError("Match overrides document exceeds maximum entry limit")
        overrides = [self._validate_entry(entry) for entry in value["overrides"]]
        return {"version": self.VERSION, "overrides": overrides}

    def list_overrides(self) -> list[dict[str, Any]]:
        """Return all stored overrides sorted by updated_at descending."""
        with self._lock:
            items = [deepcopy(item) for item in self._document["overrides"]]
        items.sort(key=lambda item: str(item.get("updated_at") or ""), reverse=True)
        return items

    def get_override(self, override_id: str) -> dict[str, Any] | None:
        target = str(override_id or "").strip()
        if not target:
            return None
        with self._lock:
            for item in self._document["overrides"]:
                if item.get("id") == target:
                    return dict(deepcopy(item))
        return None

    @persisted_mutation("_document", MatchOverrideError)
    def upsert_override(
        self,
        *,
        media_type: str,
        match_title: str,
        server_type: str = "any",
        match_year: int | None = None,
        show_rating_key: str | None = None,
        ids: dict[str, Any] | None = None,
        ids_scope: str | None = None,
        override_title: str | None = None,
        override_show_year: int | None = None,
        override_year: int | None = None,
        notes: str = "",
    ) -> dict[str, Any]:
        """Insert or update a catalog match override keyed by identity tuple."""
        now = self._now()
        entry = self._validate_entry(
            {
                "id": self._id(),
                "media_type": media_type,
                "server_type": server_type,
                "match_title": match_title,
                "match_year": match_year,
                "show_rating_key": show_rating_key,
                "ids": ids or {},
                "ids_scope": ids_scope,
                "override_title": override_title,
                "override_show_year": override_show_year,
                "override_year": override_year,
                "notes": notes,
                "hit_count": 0,
                "last_applied_at": None,
                "created_at": now,
                "updated_at": now,
            }
        )
        dedupe_key = (
            entry["media_type"],
            entry["server_type"],
            entry["show_rating_key"] or "",
            entry["normalized_title"],
            entry["match_year"],
        )
        overrides: list[dict[str, Any]] = self._document["overrides"]
        for existing in overrides:
            existing_key = (
                existing.get("media_type"),
                existing.get("server_type"),
                existing.get("show_rating_key") or "",
                existing.get("normalized_title"),
                existing.get("match_year"),
            )
            if existing_key == dedupe_key:
                entry["id"] = existing["id"]
                entry["created_at"] = existing.get("created_at") or now
                entry["hit_count"] = existing.get("hit_count", 0)
                entry["last_applied_at"] = existing.get("last_applied_at")
                existing.clear()
                existing.update(entry)
                self._save()
                return deepcopy(existing)
        if len(overrides) >= self.MAX_OVERRIDES:
            raise MatchOverrideError("Maximum number of match overrides reached")
        overrides.append(entry)
        self._save()
        return deepcopy(entry)

    @persisted_mutation("_document", MatchOverrideError)
    def delete_override(self, override_id: str) -> bool:
        """Delete an override by ID. Returns True if removed."""
        target = str(override_id or "").strip()
        if not target:
            return False
        overrides: list[dict[str, Any]] = self._document["overrides"]
        for idx, item in enumerate(overrides):
            if item.get("id") == target:
                del overrides[idx]
                self._save()
                return True
        return False

    def find_match(
        self,
        *,
        media_type: str,
        title: str | None,
        year: int | None = None,
        server_type: str = "any",
        show_rating_key: str | None = None,
    ) -> dict[str, Any] | None:
        """Find the best matching override using strict precedence without year collisions."""
        raw_type = str(media_type or "").strip().lower()
        norm_type = "episode" if raw_type == "show" else raw_type
        if norm_type not in self.ALLOWED_MEDIA_TYPES:
            return None
        norm_server = str(server_type or "any").strip().lower()
        if norm_server not in self.ALLOWED_SERVERS:
            norm_server = "any"
        norm_title = _normalize_title(title)
        norm_rk = str(show_rating_key).strip() if show_rating_key is not None and str(show_rating_key).strip() else None

        with self._lock:
            candidates = [item for item in self._document["overrides"] if item.get("media_type") == norm_type]
            if not candidates:
                return None

            # 1 & 2: show_rating_key exact server, then "any"
            if norm_rk is not None:
                for target_srv in (norm_server, "any") if norm_server != "any" else ("any",):
                    for item in candidates:
                        if item.get("server_type") == target_srv and item.get("show_rating_key") == norm_rk:
                            return dict(deepcopy(item))

            if not norm_title:
                return None

            title_matches = [item for item in candidates if item.get("normalized_title") == norm_title]
            if not title_matches:
                return None

            server_order: tuple[str, ...] = (norm_server, "any") if norm_server != "any" else ("any",)

            # 3 & 4: exact year match (never match conflicting year)
            if year is not None:
                for target_srv in server_order:
                    for item in title_matches:
                        if item.get("server_type") == target_srv and item.get("match_year") == year:
                            return dict(deepcopy(item))

            # 5 & 6: wildcard (match_year is None)
            for target_srv in server_order:
                for item in title_matches:
                    if item.get("server_type") == target_srv and item.get("match_year") is None:
                        return dict(deepcopy(item))

            # 7: when caller omits year, allow unique year-specific override only
            if year is None:
                if len(title_matches) == 1:
                    only = title_matches[0]
                    if only.get("server_type") in server_order:
                        return dict(deepcopy(only))
                same_server = [item for item in title_matches if item.get("server_type") == norm_server]
                if len(same_server) == 1:
                    return dict(deepcopy(same_server[0]))

        return None

    def record_hit(self, override_id: str) -> None:
        """Record an applied override hit only after viewing eligibility permits disclosure."""
        self._record_hit(override_id)

    def _record_hit(self, override_id: str) -> None:
        with self._lock:
            if self._future_schema_version is not None:
                return
            for item in self._document["overrides"]:
                if item.get("id") == override_id:
                    item["hit_count"] = int(item.get("hit_count", 0)) + 1
                    item["last_applied_at"] = self._now()
                    try:
                        self._save()
                    except Exception as exc:
                        logger.warning("Could not persist match override hit count: %s", exc)
                    break

    def apply_to_media(
        self, media: ParsedMedia, *, record_hit: bool = True
    ) -> tuple[ParsedMedia, dict[str, Any] | None]:
        """Enrich a ParsedMedia instance from a matching override while preserving episode ID scoping."""
        if media.media_type == "episode":
            # Never fall back from show_year to episode media.year.
            lookup_title = media.show_title
            lookup_year = media.show_year
            lookup_rk = _extract_show_rating_key(media)
        elif media.media_type == "movie":
            lookup_title = media.title
            lookup_year = media.year
            lookup_rk = media.rating_key
        else:
            return media, None

        override = self.find_match(
            media_type=media.media_type,
            title=lookup_title,
            year=lookup_year,
            server_type=media.server_type,
            show_rating_key=lookup_rk,
        )
        if override is None:
            return media, None

        updates: dict[str, Any] = {}
        ov_ids: dict[str, str | int] = dict(override.get("ids") or {})

        if media.media_type == "episode":
            if ov_ids:
                if override.get("ids_scope") == "episode":
                    updates["ids"] = {**media.ids, **ov_ids}
                    updates["ids_scope"] = "episode"
                else:
                    updates["show_ids"] = {**media.show_ids, **ov_ids}
                    if not media.ids:
                        updates["ids_scope"] = "show"
            if override.get("override_title"):
                updates["show_title"] = str(override["override_title"])
            if override.get("override_show_year") is not None:
                updates["show_year"] = int(override["override_show_year"])
        else:
            if ov_ids:
                updates["ids"] = {**media.ids, **ov_ids}
            if override.get("override_title"):
                updates["title"] = str(override["override_title"])
            if override.get("override_year") is not None:
                updates["year"] = int(override["override_year"])

        if not updates:
            return media, None

        # Validate literal typing for ids_scope before model_copy.
        if "ids_scope" in updates:
            scope: Literal["auto", "show", "episode"] = updates["ids_scope"]
            updates["ids_scope"] = scope

        enriched = media.model_copy(update=updates)
        if record_hit:
            self._record_hit(str(override["id"]))
        return enriched, override

    def apply_to_library_row(self, kind: str, server_type: str, row: dict[str, Any]) -> dict[str, Any]:
        """Enrich a media server library row for reconciliation without recording hits."""
        if kind == "episode":
            # Never fall back from show_year to episode row year.
            lookup_title = row.get("show_title")
            raw_year = row.get("show_year")
            lookup_year = int(raw_year) if isinstance(raw_year, int) and not isinstance(raw_year, bool) else None
            raw_rk = row.get("show_rating_key") or row.get("series_id")
            lookup_rk = str(raw_rk).strip() if raw_rk is not None and str(raw_rk).strip() else None
        elif kind == "movie":
            lookup_title = row.get("title")
            raw_year = row.get("year")
            lookup_year = int(raw_year) if isinstance(raw_year, int) and not isinstance(raw_year, bool) else None
            raw_rk = row.get("rating_key")
            lookup_rk = str(raw_rk).strip() if raw_rk is not None and str(raw_rk).strip() else None
        else:
            return row

        override = self.find_match(
            media_type=kind,
            title=str(lookup_title) if lookup_title is not None else None,
            year=lookup_year,
            server_type=server_type,
            show_rating_key=lookup_rk,
        )
        if override is None:
            return row

        result = dict(row)
        ov_ids: dict[str, str | int] = dict(override.get("ids") or {})
        if kind == "episode":
            if ov_ids and override.get("ids_scope") != "episode":
                existing_series = result.get("series_ids")
                base_series = dict(existing_series) if isinstance(existing_series, dict) else {}
                result["series_ids"] = {**base_series, **ov_ids}
            elif ov_ids and override.get("ids_scope") == "episode":
                existing_ids = result.get("ids")
                base_ids = dict(existing_ids) if isinstance(existing_ids, dict) else {}
                result["ids"] = {**base_ids, **ov_ids}
            if override.get("override_title"):
                result["show_title"] = str(override["override_title"])
            if override.get("override_show_year") is not None:
                result["show_year"] = int(override["override_show_year"])
        else:
            if ov_ids:
                existing_ids = result.get("ids")
                base_ids = dict(existing_ids) if isinstance(existing_ids, dict) else {}
                result["ids"] = {**base_ids, **ov_ids}
            if override.get("override_title"):
                result["title"] = str(override["override_title"])
            if override.get("override_year") is not None:
                result["year"] = int(override["override_year"])
        return result

    def apply_to_cross_sync_item(self, item: dict[str, Any]) -> dict[str, Any]:
        """Enrich missing IDs on a cross-tracker sync item without mutating input."""
        raw_type = str(item.get("media_type") or "").strip().lower()
        kind = "episode" if raw_type in {"episode", "show"} else ("movie" if raw_type == "movie" else "")
        if not kind:
            return item
        if kind == "episode":
            lookup_title = item.get("show_title") or item.get("title")
            raw_year = item.get("show_year")
        else:
            lookup_title = item.get("title")
            raw_year = item.get("year")
        lookup_year = int(raw_year) if isinstance(raw_year, int) and not isinstance(raw_year, bool) else None
        override = self.find_match(
            media_type=kind,
            title=str(lookup_title) if lookup_title is not None else None,
            year=lookup_year,
            server_type="any",
        )
        if override is None:
            return item
        result = dict(item)
        ov_ids: dict[str, str | int] = dict(override.get("ids") or {})
        if ov_ids:
            existing_ids = result.get("ids")
            base_ids = dict(existing_ids) if isinstance(existing_ids, dict) else {}
            merged = {**base_ids}
            for key, val in ov_ids.items():
                if not merged.get(key):
                    merged[key] = val
            result["ids"] = merged
        return result
