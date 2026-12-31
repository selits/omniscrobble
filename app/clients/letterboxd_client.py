"""Letterboxd Social Film Diary Client and Import CSV Generator for Omniscrobble.

Automatically logs completed movies (>= 90% or scrobble stop) and ratings into a
local Letterboxd Diary store, and generates official RFC-4180 Letterboxd Import CSVs
ready for 1-click import at https://letterboxd.com/import/.
"""

from __future__ import annotations

import csv
import io
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterator, Optional

from app.clocks import Clock, resolve_clock
from app.config import Config
from app.plex_parser import ParsedMedia
from app.services.atomic_writer import atomic_write_json
from app.services.eligibility import EligibilityPolicy, media_file_path
from app.services.operation_conversion import saved_observation_context, source_facts_from_media

if TYPE_CHECKING:
    from app.services.settings_manager import SettingsManager

logger = logging.getLogger("omniscrobble.letterboxd_client")
_SOURCE_CONTEXT = "_source_context"


def _visible_entry(entry: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in entry.items() if key != _SOURCE_CONTEXT}


def _same_source(existing: dict[str, Any], source: dict[str, Any] | None, *, same_session: bool) -> bool:
    saved = existing.get(_SOURCE_CONTEXT)
    if not isinstance(saved, dict) or source is None:
        return saved is None and source is None
    ignored = {"original_event", "native_item_id"}
    if saved.get("native_item_id") and source.get("native_item_id"):
        if saved["native_item_id"] != source["native_item_id"]:
            return False
    if not same_session:
        ignored.add("session_id")
    return {key: value for key, value in saved.items() if key not in ignored} == {
        key: value for key, value in source.items() if key not in ignored
    }


class LetterboxdClient:
    """Client for Letterboxd diary logging and CSV import generation."""

    def __init__(
        self,
        config: type[Config] = Config,
        username: Optional[str] = None,
        data_file: Optional[Path] = None,
        diary_file: Optional[Path] = None,
        *,
        clock: Clock | None = None,
        eligibility_policy: EligibilityPolicy | None = None,
        settings: SettingsManager | None = None,
    ):
        self._clock = resolve_clock(clock)
        self.config = config
        self.eligibility_policy = eligibility_policy
        self._settings = settings
        self._username = username
        base_dir = getattr(config, "DATA_DIR", getattr(config, "BASE_DIR", Path(".")) / "data")
        self.data_file = diary_file or data_file or (Path(base_dir) / "letterboxd_diary.json")
        self._entries: list[dict[str, Any]] = []
        self._load_entries()

    def _load_entries(self) -> None:
        if self.data_file and self.data_file.exists():
            try:
                with open(self.data_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                self._entries = [entry for entry in data if isinstance(entry, dict)] if isinstance(data, list) else []
            except Exception as e:
                logger.error("Failed to load Letterboxd diary from %s: %s", self.data_file, e)
                self._entries = []
        else:
            self._entries = []

    def _save_entries(self, entries: list[dict[str, Any]]) -> None:
        atomic_write_json(self.data_file, entries)
        self._entries = entries

    def is_enabled(self) -> bool:
        enabled = (
            self._settings.is_tracker_enabled("letterboxd")
            if self._settings is not None
            else getattr(self.config, "LETTERBOXD_ENABLED", True)
        )
        return self.is_configured() and enabled

    @property
    def username(self) -> str:
        if self._settings is not None:
            return str(self._settings.get_tracker_credentials("letterboxd")["username"])
        return (self._username or getattr(self.config, "LETTERBOXD_USERNAME", "") or "").strip()

    def is_configured(self) -> bool:
        return bool(self.username or (self._settings and self._settings.is_letterboxd_local_diary_enabled()))

    async def check_connection(self) -> dict[str, Any]:
        """Return Letterboxd diary status and export metrics."""
        count = sum(1 for _ in self._admitted_entries())
        configured = self.is_configured()
        return {
            "name": "Letterboxd",
            "configured": configured,
            "authenticated": False,
            "enabled": self.is_enabled(),
            "status": "connected" if configured else "unconfigured",
            "username": self.username,
            "user": self.username,
            "diary_count": count,
            "message": f"Local diary has {count} films available for CSV export.",
        }

    async def log_movie_entry(
        self,
        title: str,
        year: Optional[int] = None,
        rating: Optional[float | int] = None,
        watched_date: Optional[str] = None,
        imdb_id: Optional[str] = None,
        tmdb_id: Optional[int | str] = None,
        tags: Optional[list[str] | str] = None,
        review: Optional[str] = None,
        rewatch: bool = False,
        *,
        eligibility_media: ParsedMedia | None = None,
        source_service: str | None = None,
    ) -> dict[str, Any]:
        """Record a completed film in the Letterboxd Diary."""
        if not self.is_enabled():
            return {"status": "skipped", "reason": "Letterboxd diary logging is inactive."}
        if not title:
            return {"status": "ignored", "reason": "Missing title"}

        source = None
        if eligibility_media is not None:
            media = eligibility_media
            source = source_facts_from_media(media, service=source_service)
            if not source_service and not media.raw_payload and "server_type" not in media.model_fields_set:
                # Some normalized, standalone inputs carry only a profile label.
                source["service"] = None
            source.update(
                duration_ms=media.duration_ms,
                library_section_title=media.library_section_title,
                file_path=media_file_path(media) or None,
            )

        date_str = watched_date or datetime.fromtimestamp(self._clock(), timezone.utc).strftime("%Y-%m-%d")

        # Letterboxd ratings are 0.5 to 5.0 (mapped from 1-10)
        lb_rating = None
        if rating is not None and float(rating) > 0:
            lb_rating = round(float(rating) / 2.0, 1)

        is_rewatch = bool(
            rewatch
            or any(
                str(existing.get("Title") or existing.get("title") or "").lower() == title.lower()
                and str(existing.get("Year") or existing.get("year") or "") == str(year or "")
                and _same_source(existing, source, same_session=False)
                for existing in self._entries
            )
        )

        entry: dict[str, Any] = {
            "title": title,
            "year": year or "",
            "rating": rating if rating is not None else "",
            "stars": lb_rating if lb_rating is not None else "",
            "watched_date": date_str,
            "tags": tags if tags is not None else [],
            "review": review or "",
            "Title": title,
            "Year": year or "",
            "Rating": lb_rating if lb_rating is not None else "",
            "Rating10": rating if rating is not None else "",
            "WatchedDate": date_str,
            "Rewatch": "Yes" if is_rewatch else "No",
            "Tags": tags if tags is not None else [],
            "Review": review or "",
            "imdb_id": str(imdb_id) if imdb_id else "",
            "tmdb_id": str(tmdb_id) if tmdb_id else "",
            "logged_at": datetime.fromtimestamp(self._clock(), timezone.utc).isoformat(),
        }
        if source is not None:
            entry[_SOURCE_CONTEXT] = source

        # Prevent duplicate entries on the same watched date unless explicitly logging a distinct rewatch
        if not rewatch:
            for index, existing in enumerate(self._entries):
                if (
                    str(existing.get("Title") or existing.get("title") or "").lower() == title.lower()
                    and str(existing.get("Year") or existing.get("year") or "") == str(year or "")
                    and (existing.get("WatchedDate") or existing.get("watched_date")) == date_str
                    and _same_source(existing, source, same_session=True)
                ):
                    existing = existing.copy()
                    if lb_rating:
                        existing["Rating"] = lb_rating
                        existing["Rating10"] = rating
                        existing["rating"] = rating
                        existing["stars"] = lb_rating
                    if tags is not None:
                        existing["Tags"] = tags
                        existing["tags"] = tags
                    if review:
                        existing["Review"] = review
                        existing["review"] = review
                    if is_rewatch:
                        existing["Rewatch"] = "Yes"
                    entries = self._entries.copy()
                    entries[index] = existing
                    self._save_entries(entries)
                    return {
                        "status": "updated",
                        "success": True,
                        "title": title,
                        "year": year,
                        "rating": rating,
                        "stars": lb_rating,
                        "rating10": rating,
                        "tags": tags,
                        "entry": _visible_entry(existing),
                    }

        self._save_entries([*self._entries, entry])
        logger.info("Logged film to Letterboxd Diary: %s (%s)", title, year)
        return {
            "status": "logged",
            "success": True,
            "title": title,
            "year": year,
            "rating": rating,
            "stars": lb_rating,
            "rating10": rating,
            "tags": tags,
            "entry": _visible_entry(entry),
        }

    def _admitted_entries(self) -> Iterator[dict[str, Any]]:
        for entry in self._entries:
            title = entry.get("Title") or entry.get("title")
            if not isinstance(title, str) or not title.strip():
                continue
            if self.eligibility_policy is not None:
                saved = entry.get(_SOURCE_CONTEXT)
                source = saved if isinstance(saved, dict) else {}
                duration = source.get("duration_ms")
                library = source.get("library_section_title")
                path = source.get("file_path")
                profile = source.get("source_profile")
                service = source.get("service")
                year_raw = str(entry.get("Year") or entry.get("year") or "").strip()
                year_val = int(year_raw) if year_raw.isdigit() else None
                media = ParsedMedia(
                    event="letterboxd.export",
                    username=profile if isinstance(profile, str) else "",
                    server_type=service if isinstance(service, str) else "",
                    media_type="movie",
                    title=title,
                    year=year_val,
                    ids={key: entry[f"{key}_id"] for key in ("imdb", "tmdb") if entry.get(f"{key}_id")},
                    duration_ms=duration if type(duration) is int else None,
                    library_section_title=library if isinstance(library, str) else None,
                    file_path=path if isinstance(path, str) else None,
                )
                # Every Letterboxd diary row exports a dated watch entry, even
                # when originally created by a rating event.
                diary_source = {**source, "original_event": "letterboxd.export"}
                if not self.eligibility_policy.saved_viewing(
                    media,
                    context=saved_observation_context(media, diary_source),
                    occurred_at=entry.get("WatchedDate") or entry.get("watched_date"),
                    persist=False,
                ).eligible:
                    continue
            yield entry

    def generate_csv(self) -> str:
        """Generate official Letterboxd import CSV string conforming to Letterboxd specification.

        Header columns: Title,Year,WatchedDate,Rating10,Rating,Rewatch,Tags,Review,imdbID,tmdbID
        """
        output = io.StringIO()
        writer = csv.writer(output, lineterminator="\n")
        writer.writerow(
            ["Title", "Year", "WatchedDate", "Rating10", "Rating", "Rewatch", "Tags", "Review", "imdbID", "tmdbID"]
        )

        for entry in self._admitted_entries():
            tags = entry.get("Tags", entry.get("tags", ""))
            tags_str = ",".join(tags) if isinstance(tags, list) else str(tags)
            writer.writerow(
                [
                    entry.get("Title", entry.get("title", "")),
                    entry.get("Year", entry.get("year", "")),
                    entry.get("WatchedDate", entry.get("watched_date", "")),
                    entry.get("Rating10", ""),
                    entry.get("Rating", ""),
                    entry.get("Rewatch", ""),
                    tags_str,
                    entry.get("Review", ""),
                    entry.get("imdb_id", ""),
                    entry.get("tmdb_id", ""),
                ]
            )

        return output.getvalue()

    def generate_csv_export(self) -> str:
        """Alias for generate_csv()."""
        return self.generate_csv()

    def get_entries(self, limit: int = 50) -> list[dict[str, Any]]:
        return [_visible_entry(entry) for entry in list(self._admitted_entries())[:limit]]

    def restore_entries(self, entries: object) -> None:
        """Install a validated stored diary before serving new exports."""
        if not isinstance(entries, list) or any(not isinstance(entry, dict) for entry in entries):
            raise ValueError("The Letterboxd diary must contain a list of entries.")
        self._save_entries(entries)

    def get_diary_entries(self, limit: int = 50) -> list[dict[str, Any]]:
        """Alias for get_entries()."""
        return self.get_entries(limit=limit)

    def clear_entries(self) -> int:
        count = len(self._entries)
        self._save_entries([])
        return count

    @staticmethod
    def _entry_dedupe_key(entry: dict[str, Any]) -> tuple[str, str, str]:
        title = str(entry.get("Title") or entry.get("title") or "").strip().lower()
        year = str(entry.get("Year") or entry.get("year") or "").strip()
        watched = str(entry.get("WatchedDate") or entry.get("watched_date") or "").strip()[:10]
        return (title, year, watched)

    def _admit_imported_entry(self, entry: dict[str, Any]) -> bool:
        if self.eligibility_policy is None:
            return True
        year_raw = str(entry.get("Year") or entry.get("year") or "").strip()
        year_val = int(year_raw) if year_raw.isdigit() else None
        media = ParsedMedia(
            event="letterboxd.import",
            username=self.username,
            server_type="letterboxd_import",
            media_type="movie",
            title=str(entry.get("Title") or entry.get("title") or ""),
            year=year_val,
            ids={key: entry[f"{key}_id"] for key in ("imdb", "tmdb") if entry.get(f"{key}_id")},
        )
        return bool(
            self.eligibility_policy.saved_viewing(
                media,
                context=saved_observation_context(media, _IMPORT_SOURCE_CONTEXT),
                occurred_at=entry.get("WatchedDate") or entry.get("watched_date") or None,
                persist=False,
            ).eligible
        )

    def preview_csv_import(self, csv_text: str) -> dict[str, Any]:
        """Parse and validate a Letterboxd CSV without modifying the local diary."""
        parsed = parse_letterboxd_csv(csv_text)
        existing_keys = {self._entry_dedupe_key(item) for item in self._entries}
        to_add: list[dict[str, Any]] = []
        duplicates = 0
        excluded_privacy = 0
        for row in parsed:
            key = self._entry_dedupe_key(row)
            if key in existing_keys:
                duplicates += 1
                continue
            if not self._admit_imported_entry(row):
                excluded_privacy += 1
                continue
            existing_keys.add(key)
            to_add.append(row)
        return {
            "parsed": len(parsed),
            "to_import": len(to_add),
            "duplicates": duplicates,
            "excluded_privacy": excluded_privacy,
            "sample": [_visible_entry(row) for row in to_add[:5]],
        }

    def import_csv_entries(self, csv_text: str) -> dict[str, Any]:
        """Import non-duplicate, eligible entries from a Letterboxd CSV into the local diary."""
        parsed = parse_letterboxd_csv(csv_text)
        existing_keys = {self._entry_dedupe_key(item) for item in self._entries}
        added: list[dict[str, Any]] = []
        duplicates = 0
        excluded_privacy = 0
        for row in parsed:
            key = self._entry_dedupe_key(row)
            if key in existing_keys:
                duplicates += 1
                continue
            if not self._admit_imported_entry(row):
                excluded_privacy += 1
                continue
            existing_keys.add(key)
            row_copy = dict(row)
            row_copy[_SOURCE_CONTEXT] = dict(_IMPORT_SOURCE_CONTEXT)
            added.append(row_copy)
        if added:
            self._save_entries(added + self._entries)
        return {
            "status": "ok",
            "parsed": len(parsed),
            "imported": len(added),
            "duplicates": duplicates,
            "excluded_privacy": excluded_privacy,
            "diary_count": len(self._entries),
        }

    async def close(self) -> None:
        pass


_IMPORT_SOURCE_CONTEXT: dict[str, str] = {"service": "letterboxd_import", "original_event": "letterboxd.import"}
_MAX_IMPORT_BYTES = 5_242_880  # 5 MiB
_MAX_IMPORT_ROWS = 10_000


def _normalize_watched_date(raw: str) -> str:
    candidate = raw.strip()[:10]
    if not candidate:
        return ""
    try:
        datetime.strptime(candidate, "%Y-%m-%d")
    except ValueError:
        return ""
    return candidate


def parse_letterboxd_csv(csv_text: str) -> list[dict[str, Any]]:
    """Parse official Letterboxd CSV exports (diary/watched/ratings) or Omniscrobble exports."""
    if not isinstance(csv_text, str) or not csv_text.strip():
        raise ValueError("CSV content is empty.")
    if len(csv_text.encode("utf-8")) > _MAX_IMPORT_BYTES:
        raise ValueError("CSV file exceeds the 5 MiB maximum size.")

    csv_text = csv_text.lstrip("\ufeff")
    reader = csv.DictReader(io.StringIO(csv_text))
    if not reader.fieldnames:
        raise ValueError("CSV header row is missing.")

    entries: list[dict[str, Any]] = []
    for idx, raw_row in enumerate(reader):
        if idx >= _MAX_IMPORT_ROWS:
            raise ValueError(f"CSV file exceeds the maximum of {_MAX_IMPORT_ROWS} rows.")
        row = {str(k or "").strip().lower(): str(v or "").strip() for k, v in raw_row.items()}
        title = row.get("title") or row.get("name") or ""
        if not title:
            continue
        year = row.get("year", "")
        watched_date = _normalize_watched_date(
            row.get("watcheddate") or row.get("watched date") or row.get("date") or ""
        )
        rating_10_raw = row.get("rating10", "")
        rating_5_raw = row.get("rating", "")
        rating_10: str = ""
        rating_5: str = ""
        if rating_10_raw:
            try:
                val10 = float(rating_10_raw)
                if 0.0 < val10 <= 10.0:
                    rating_10 = str(int(val10)) if val10.is_integer() else f"{val10:.1f}"
                    rating_5 = f"{round((val10 / 2.0) * 2) / 2:.1f}".rstrip("0").rstrip(".")
            except ValueError:
                pass
        elif rating_5_raw:
            try:
                val5 = float(rating_5_raw)
                if 0.0 < val5 <= 5.0:
                    rating_5 = f"{val5:.1f}".rstrip("0").rstrip(".")
                    val10 = val5 * 2.0
                    rating_10 = str(int(val10)) if val10.is_integer() else f"{val10:.1f}"
            except ValueError:
                pass

        tags = row.get("tags", "")
        review = row.get("review", "")
        entry: dict[str, Any] = {
            "title": title,
            "year": year,
            "watched_date": watched_date,
            "rating": rating_10,
            "stars": rating_5,
            "tags": tags,
            "review": review,
            "Title": title,
            "Year": year,
            "WatchedDate": watched_date,
            "Rating10": rating_10,
            "Rating": rating_5,
            "Rewatch": row.get("rewatch", ""),
            "Tags": tags,
            "Review": review,
            "imdb_id": row.get("imdbid") or row.get("imdb_id") or "",
            "tmdb_id": row.get("tmdbid") or row.get("tmdb_id") or "",
        }
        uri = row.get("letterboxd uri") or ""
        if uri:
            entry["letterboxd_uri"] = uri
        entries.append(entry)
    return entries
