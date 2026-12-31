"""Automated lifecycle rules for local Omniscrobble Watch Lists."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Literal

from app.services.watch_list_manager import WatchListError, WatchListManager

if TYPE_CHECKING:
    from app.clients.radarr_client import RadarrClient
    from app.clients.sonarr_client import SonarrClient
    from app.clients.trakt_client import TraktClient
    from app.plex_parser import ParsedMedia
    from app.services.eligibility import EligibilityPolicy
    from app.services.settings_manager import SettingsManager
    from app.services.user_manager import UserClientManager

logger = logging.getLogger("omniscrobble.watch_list_lifecycle")

ENDED_STATUSES = {"ended", "canceled"}


def _episode_counts_as_final_completion(
    progress: dict[str, Any],
    *,
    season: int | None,
    episode: int | None,
) -> bool:
    """Return True if progress shows all aired regular episodes are watched."""
    try:
        aired = int(progress.get("aired") or 0)
        completed = int(progress.get("completed") or 0)
    except (TypeError, ValueError):
        return False
    if aired <= 0:
        return False
    if completed >= aired:
        return True
    if completed == aired - 1 and season is not None and episode is not None:
        seasons = progress.get("seasons")
        if isinstance(seasons, list):
            for entry in seasons:
                if not isinstance(entry, dict) or entry.get("number") != season:
                    continue
                episodes = entry.get("episodes")
                if isinstance(episodes, list):
                    for ep in episodes:
                        if isinstance(ep, dict) and ep.get("number") == episode and ep.get("completed") is False:
                            return True
    return False


class WatchListLifecycle:
    """Coordinates auto-removal, auto-addition, and *Arr library imports for Watch Lists."""

    def __init__(
        self,
        *,
        watch_list_mgr: WatchListManager,
        settings_mgr: SettingsManager,
        trakt: TraktClient,
        sonarr: SonarrClient | None = None,
        radarr: RadarrClient | None = None,
        user_mgr: UserClientManager | None = None,
        eligibility: EligibilityPolicy | None = None,
    ) -> None:
        self.watch_list_mgr = watch_list_mgr
        self.settings_mgr = settings_mgr
        self.trakt = trakt
        self.sonarr = sonarr
        self.radarr = radarr
        self.user_mgr = user_mgr
        self.eligibility = eligibility

    def _finish_predicate(self, watch_list: dict[str, Any]) -> bool:
        return WatchListManager.effective_auto_remove_on_finish(
            watch_list,
            self.settings_mgr.is_watch_lists_auto_remove_on_finish_enabled(),
        )

    def _resolve_trakt_client(self, username: str | None) -> TraktClient:
        """Resolve a user's linked Trakt client, falling back to primary on invalid/unauthenticated profiles."""
        if self.user_mgr is None or not (username or "").strip():
            return self.trakt
        try:
            candidate = self.user_mgr.get_client(username)
        except ValueError:
            return self.trakt
        if candidate is not self.trakt and not candidate.is_authenticated():
            return self.trakt
        return candidate

    def _finish_predicate_for(
        self, viewer: str | None, *, trakt_client: TraktClient | None = None
    ) -> Callable[[dict[str, Any]], bool]:
        viewer_norm = str(viewer or "").strip().lower()
        is_secondary_viewer = bool(viewer_norm and trakt_client is not None and trakt_client is not self.trakt)

        def _eligible(watch_list: dict[str, Any]) -> bool:
            if not self._finish_predicate(watch_list):
                return False
            owner = str(watch_list.get("owner") or "").strip().lower()
            members = watch_list.get("members") or {}
            if owner and owner != "admin":
                return viewer_norm == owner or members.get(viewer_norm) == "editor"
            if is_secondary_viewer and members.get(viewer_norm) != "editor":
                return False
            return True

        return _eligible

    def _arr_delete_predicate(self, watch_list: dict[str, Any]) -> bool:
        return WatchListManager.effective_auto_remove_on_arr_delete(
            watch_list,
            self.settings_mgr.is_watch_lists_auto_remove_on_arr_delete_enabled(),
        )

    @staticmethod
    def _arr_add_predicate(source: Literal["sonarr", "radarr"]) -> Callable[[dict[str, Any]], bool]:
        def _matches(watch_list: dict[str, Any]) -> bool:
            return watch_list.get("auto_add_from_arr", "none") in {source, "both"}

        return _matches

    async def _resolve_trakt_show_id(
        self,
        *,
        ids: dict[str, Any],
        title: str | None,
        year: int | None,
        trakt_client: TraktClient | None = None,
    ) -> str | int | None:
        client = trakt_client or self.trakt
        for id_type in ("imdb", "tvdb", "tmdb"):
            raw = ids.get(id_type)
            if raw is None or not str(raw).strip():
                continue
            try:
                results = await client.lookup_by_external_id(id_type, raw, media_type="show")
            except Exception as exc:
                logger.warning("Trakt external ID lookup failed for %s=%s: %s", id_type, raw, exc)
                continue
            for row in results:
                show = row.get("show") if isinstance(row, dict) else None
                trakt_id = (show.get("ids") or {}).get("trakt") if isinstance(show, dict) else None
                if trakt_id:
                    return int(trakt_id)
        if title:
            expected_title = WatchListManager._normalize_title(title)
            try:
                results = await client.search_show(title, year=year)
            except Exception as exc:
                logger.warning("Trakt show search failed for '%s': %s", title, exc)
                return None
            for row in results:
                show = row.get("show") if isinstance(row, dict) else None
                if not isinstance(show, dict):
                    continue
                if WatchListManager._normalize_title(show.get("title")) != expected_title:
                    continue
                show_year = show.get("year")
                if year is not None and (show_year is None or int(show_year) != int(year)):
                    continue
                trakt_id = (show.get("ids") or {}).get("trakt")
                if trakt_id:
                    return int(trakt_id)
        return None

    async def handle_completed_media(self, parsed: ParsedMedia) -> list[dict[str, str]]:
        """Auto-remove finished movies and truly ended, fully watched shows from eligible Watch Lists."""
        try:
            if self.eligibility is not None and not self.eligibility.live_viewing(parsed).eligible:
                return []

            media_type = str(parsed.media_type or "").lower()
            title: str | None
            if media_type == "movie":
                media_types = {"movie"}
                title = parsed.title
                year = parsed.year
                ids = dict(parsed.ids or {})
            elif media_type == "episode":
                media_types = {"tv", "anime"}
                title = parsed.show_title
                # Never fall back from show_year to episode air year.
                year = parsed.show_year
                # Prefer explicit show_ids; only fall back to parsed.ids when explicitly show-scoped.
                if getattr(parsed, "show_ids", None):
                    ids = dict(parsed.show_ids)
                elif parsed.ids_scope == "show":
                    ids = dict(parsed.ids or {})
                else:
                    ids = {}
            else:
                return []

            trakt_client = self._resolve_trakt_client(parsed.username)
            viewer_norm = str(parsed.username or "").strip().lower()
            is_secondary_viewer = bool(viewer_norm and trakt_client is not self.trakt)
            if media_type == "movie":
                if not is_secondary_viewer:
                    await self._apply_radarr_hygiene(title=title or "", year=year, ids=ids)
            sonarr_hygiene_active = (
                media_type == "episode" and not is_secondary_viewer and self._sonarr_hygiene_enabled()
            )
            finish_predicate = self._finish_predicate_for(parsed.username, trakt_client=trakt_client)
            matches = self.watch_list_mgr.find_matching_items(
                media_types,
                title=title,
                year=year,
                ids=ids,
                list_predicate=finish_predicate,
            )
            if not matches and not sonarr_hygiene_active:
                return []

            if media_type == "movie":
                removed = self.watch_list_mgr.remove_matching_items(
                    media_types,
                    title=title,
                    year=year,
                    ids=ids,
                    list_predicate=finish_predicate,
                )
                if removed:
                    logger.info(
                        "Auto-removed completed movie '%s' from %d watch list(s).",
                        title,
                        len(removed),
                    )
                return removed

            if not trakt_client.is_authenticated():
                return []

            merged_ids: dict[str, Any] = {}
            for _, item in matches:
                for key, val in (item.get("ids") or {}).items():
                    if key not in merged_ids and val is not None and str(val).strip():
                        merged_ids[key] = val
            for key, val in ids.items():
                if val is not None and str(val).strip():
                    merged_ids[key] = val

            trakt_id = await self._resolve_trakt_show_id(
                ids=merged_ids,
                title=title,
                year=year,
                trakt_client=trakt_client,
            )
            if not trakt_id:
                return []

            details = await trakt_client.get_show_details(trakt_id)
            status = str((details or {}).get("status") or "").strip().lower()
            if status not in ENDED_STATUSES:
                return []

            progress = await trakt_client.get_show_watched_progress(trakt_id)
            if not isinstance(progress, dict):
                return []
            if not _episode_counts_as_final_completion(
                progress,
                season=parsed.season,
                episode=parsed.episode,
            ):
                return []

            if sonarr_hygiene_active:
                await self._apply_sonarr_hygiene(title=title or "", year=year, ids=merged_ids)
            if not matches:
                return []
            removed = self.watch_list_mgr.remove_matching_items(
                media_types,
                title=title,
                year=year,
                ids=ids,
                list_predicate=finish_predicate,
            )
            if removed:
                logger.info(
                    "Auto-removed ended & completed show '%s' from %d watch list(s).",
                    title,
                    len(removed),
                )
            return removed
        except Exception as exc:
            logger.warning("Watch-list completion lifecycle check failed: %s", exc)
            return []

    def _sonarr_hygiene_enabled(self) -> bool:
        if self.sonarr is None or not self.sonarr.is_configured:
            return False
        if not hasattr(self.settings_mgr, "get_post_watch_hygiene_settings"):
            return False
        hygiene = self.settings_mgr.get_post_watch_hygiene_settings()
        return bool(hygiene.get("unmonitor_sonarr_ended_on_watch")) or bool(
            str(hygiene.get("sonarr_watched_tag") or "").strip()
        )

    async def _apply_radarr_hygiene(self, *, title: str, year: int | None, ids: dict[str, Any]) -> None:
        if self.radarr is None or not self.radarr.is_configured:
            return
        if not hasattr(self.settings_mgr, "get_post_watch_hygiene_settings"):
            return
        hygiene = self.settings_mgr.get_post_watch_hygiene_settings()
        unmonitor = bool(hygiene.get("unmonitor_radarr_on_watch"))
        tag_label = str(hygiene.get("radarr_watched_tag") or "").strip()
        if not unmonitor and not tag_label:
            return
        raw_tmdb = ids.get("tmdb")
        tmdb_id = int(raw_tmdb) if raw_tmdb is not None and str(raw_tmdb).isdigit() else None
        try:
            await self.radarr.apply_post_watch_hygiene(
                tmdb_id=tmdb_id,
                imdb_id=str(ids.get("imdb") or "") or None,
                title=title,
                year=year,
                unmonitor=unmonitor,
                tag_label=tag_label,
            )
        except Exception as exc:
            logger.warning("Radarr post-watch hygiene skipped (%s).", type(exc).__name__)

    async def _apply_sonarr_hygiene(
        self,
        *,
        title: str,
        year: int | None = None,
        ids: dict[str, Any],
    ) -> None:
        if self.sonarr is None or not self.sonarr.is_configured:
            return
        if not hasattr(self.settings_mgr, "get_post_watch_hygiene_settings"):
            return
        hygiene = self.settings_mgr.get_post_watch_hygiene_settings()
        unmonitor = bool(hygiene.get("unmonitor_sonarr_ended_on_watch"))
        tag_label = str(hygiene.get("sonarr_watched_tag") or "").strip()
        if not unmonitor and not tag_label:
            return
        raw_tvdb = ids.get("tvdb")
        tvdb_id = int(raw_tvdb) if raw_tvdb is not None and str(raw_tvdb).isdigit() else None
        try:
            await self.sonarr.apply_post_watch_hygiene(
                tvdb_id=tvdb_id,
                imdb_id=str(ids.get("imdb") or "") or None,
                title=title,
                year=year,
                unmonitor_if_ended=unmonitor,
                tag_label=tag_label,
            )
        except Exception as exc:
            logger.warning("Sonarr post-watch hygiene skipped (%s).", type(exc).__name__)

    def handle_arr_delete(
        self,
        source: Literal["sonarr", "radarr"],
        parsed: ParsedMedia,
    ) -> list[dict[str, str]]:
        """Auto-remove items deleted from Sonarr or Radarr from eligible Watch Lists."""
        if source == "sonarr":
            media_types = {"tv", "anime"}
            title = parsed.show_title or parsed.title
            year = parsed.show_year
        else:
            media_types = {"movie"}
            title = parsed.title
            year = parsed.year
        removed = self.watch_list_mgr.remove_matching_items(
            media_types,
            title=title,
            year=year,
            ids=dict(parsed.ids or {}),
            list_predicate=self._arr_delete_predicate,
        )
        if removed:
            logger.info(
                "Auto-removed '%s' from %d watch list(s) after %s delete.",
                title,
                len(removed),
                source.capitalize(),
            )
        return removed

    def handle_arr_availability(
        self,
        source: Literal["sonarr", "radarr"],
        status: Literal["in_library", "available"],
        parsed: ParsedMedia,
    ) -> list[dict[str, str]]:
        """Update availability status for matching Watch List items across all lists."""
        if source == "sonarr":
            media_types = {"tv", "anime"}
            title = parsed.show_title or parsed.title
            year = parsed.show_year
        else:
            media_types = {"movie"}
            title = parsed.title
            year = parsed.year
        updated = self.watch_list_mgr.update_matching_availability(
            media_types,
            service=source,
            service_status=status,
            title=title,
            year=year,
            ids=dict(parsed.ids or {}),
        )
        if updated:
            logger.info(
                "Updated %s availability to '%s' on %d watch-list item(s) for '%s'.",
                source.capitalize(),
                status,
                len(updated),
                title,
            )
        return updated

    def handle_arr_add(
        self,
        source: Literal["sonarr", "radarr"],
        parsed: ParsedMedia,
    ) -> list[dict[str, str]]:
        """Auto-add items added to Sonarr or Radarr to opted-in Watch Lists (bypasses auto_action)."""
        if source == "sonarr":
            series_type = str(((parsed.raw_payload or {}).get("series") or {}).get("seriesType") or "").lower()
            item = {
                "title": parsed.show_title or parsed.title,
                "media_type": "anime" if series_type == "anime" else "tv",
                "year": parsed.show_year,
                "ids": dict(parsed.ids or {}),
            }
        else:
            item = {
                "title": parsed.title,
                "media_type": "movie",
                "year": parsed.year,
                "ids": dict(parsed.ids or {}),
            }
        try:
            added = self.watch_list_mgr.add_item_to_matching_lists(
                item,
                list_predicate=self._arr_add_predicate(source),
            )
        except WatchListError as exc:
            logger.warning("Could not auto-add '%s' from %s: %s", item["title"], source, exc)
            added = []
        if added:
            logger.info(
                "Auto-added '%s' to %d watch list(s) from %s.",
                item["title"],
                len(added),
                source.capitalize(),
            )
        availability_updates: list[dict[str, str]] = []
        try:
            availability_updates = self.handle_arr_availability(source, "in_library", parsed)
        except WatchListError as exc:
            logger.warning("Could not update availability for '%s' from %s: %s", item["title"], source, exc)
        added_list_ids = {entry["list_id"] for entry in added}
        return added + [entry for entry in availability_updates if entry["list_id"] not in added_list_ids]

    async def _watched_movie_index(self) -> tuple[bool, list[dict[str, Any]], str | None]:
        if not self.trakt.is_authenticated():
            return False, [], "Trakt is not authenticated; skipped movie watched filter."
        try:
            rows = await self.trakt.get_watched_movies()
        except Exception as exc:
            return False, [], f"Could not load Trakt watched movies: {exc}"
        items: list[dict[str, Any]] = []
        for row in rows:
            movie = row.get("movie") if isinstance(row, dict) else None
            if isinstance(movie, dict):
                items.append(
                    {
                        "media_type": "movie",
                        "title": movie.get("title") or "",
                        "year": movie.get("year"),
                        "ids": movie.get("ids") or {},
                    }
                )
        return True, items, None

    async def _watched_show_index(self) -> tuple[bool, list[dict[str, Any]], str | None]:
        if not self.trakt.is_authenticated():
            return False, [], "Trakt is not authenticated; skipped show watched filter."
        try:
            rows = await self.trakt.get_watched_shows()
        except Exception as exc:
            return False, [], f"Could not load Trakt watched shows: {exc}"
        items: list[dict[str, Any]] = []
        for row in rows:
            show = row.get("show") if isinstance(row, dict) else None
            if not isinstance(show, dict):
                continue
            status = str(show.get("status") or "").strip().lower()
            watched_eps = 0
            for season in row.get("seasons") or []:
                if not isinstance(season, dict) or season.get("number") == 0:
                    continue
                watched_eps += len(season.get("episodes") or [])
            items.append(
                {
                    "media_type": "tv",
                    "title": show.get("title") or "",
                    "year": show.get("year"),
                    "ids": show.get("ids") or {},
                    "status": status,
                    "aired_episodes": int(show.get("aired_episodes") or 0),
                    "watched_episodes": watched_eps,
                }
            )
        return True, items, None

    async def import_from_arr(
        self,
        list_id: str,
        *,
        source: str = "both",
        tag: str | None = None,
        skip_watched: bool = True,
    ) -> dict[str, Any]:
        """Import existing Sonarr series and/or Radarr movies into one Watch List."""
        if source not in {"sonarr", "radarr", "both"}:
            raise WatchListError("Source must be sonarr, radarr, or both")
        self.watch_list_mgr._find(list_id)

        tag_needle = str(tag or "").strip().casefold()
        added_count = 0
        skipped_duplicates = 0
        skipped_watched = 0
        skipped_tag = 0
        watched_filter_applied = False
        errors: list[str] = []
        succeeded_sources = 0
        failed_sources = 0

        if source in {"sonarr", "both"} and self.sonarr and self.sonarr.is_configured:
            try:
                series_list = await self.sonarr.get_series(force_refresh=True, raise_on_error=True)
                allowed_tag_ids: set[int] | None = None
                if tag_needle:
                    tags = await self.sonarr.get_tags(raise_on_error=True)
                    allowed_tag_ids = {
                        t["id"] for t in tags if str(t.get("label") or "").strip().casefold() == tag_needle
                    }

                watched_shows: list[dict[str, Any]] = []
                if skip_watched:
                    ok, watched_shows, err = await self._watched_show_index()
                    watched_filter_applied = watched_filter_applied or ok
                    if err:
                        errors.append(err)

                candidates: list[dict[str, Any]] = []
                for show in series_list:
                    if allowed_tag_ids is not None:
                        show_tags = {int(t) for t in (show.get("tags") or []) if str(t).isdigit()}
                        if not (show_tags & allowed_tag_ids):
                            skipped_tag += 1
                            continue
                    ids: dict[str, Any] = {}
                    if show.get("tvdbId"):
                        ids["tvdb"] = int(show["tvdbId"])
                    if show.get("tmdbId"):
                        ids["tmdb"] = int(show["tmdbId"])
                    if show.get("imdbId"):
                        ids["imdb"] = str(show["imdbId"])
                    media_type = "anime" if str(show.get("seriesType") or "").lower() == "anime" else "tv"

                    if watched_shows:
                        show_status = str(show.get("status") or "").strip().lower()
                        sonarr_aired = int((show.get("statistics") or {}).get("episodeCount") or 0)
                        matched_watched = next(
                            (
                                ws
                                for ws in watched_shows
                                if WatchListManager._item_matches(
                                    ws,
                                    media_types={"tv"},
                                    title=show.get("title"),
                                    year=show.get("year"),
                                    ids=ids,
                                )
                            ),
                            None,
                        )
                        if matched_watched:
                            is_ended = show_status in ENDED_STATUSES or matched_watched["status"] in ENDED_STATUSES
                            total_aired = matched_watched["aired_episodes"] or sonarr_aired
                            if is_ended and total_aired > 0 and matched_watched["watched_episodes"] >= total_aired:
                                skipped_watched += 1
                                continue

                    candidates.append(
                        {
                            "title": str(show.get("title") or "").strip(),
                            "media_type": media_type,
                            "year": show.get("year"),
                            "ids": ids,
                        }
                    )
                if candidates:
                    batch_added, batch_dups, batch_errors = self.watch_list_mgr.add_items_to_list(list_id, candidates)
                    added_count += batch_added
                    skipped_duplicates += batch_dups
                    errors.extend(f"Sonarr {msg}" for msg in batch_errors)
                succeeded_sources += 1
            except Exception as exc:
                failed_sources += 1
                errors.append(f"Sonarr import failed: {exc}")

        if source in {"radarr", "both"} and self.radarr and self.radarr.is_configured:
            try:
                movies_list = await self.radarr.get_movies(force_refresh=True, raise_on_error=True)
                allowed_tag_ids = None
                if tag_needle:
                    tags = await self.radarr.get_tags(raise_on_error=True)
                    allowed_tag_ids = {
                        t["id"] for t in tags if str(t.get("label") or "").strip().casefold() == tag_needle
                    }

                watched_movies: list[dict[str, Any]] = []
                if skip_watched:
                    ok, watched_movies, err = await self._watched_movie_index()
                    watched_filter_applied = watched_filter_applied or ok
                    if err:
                        errors.append(err)

                movie_candidates: list[dict[str, Any]] = []
                for movie in movies_list:
                    if allowed_tag_ids is not None:
                        movie_tags = {int(t) for t in (movie.get("tags") or []) if str(t).isdigit()}
                        if not (movie_tags & allowed_tag_ids):
                            skipped_tag += 1
                            continue
                    ids = {}
                    if movie.get("tmdbId"):
                        ids["tmdb"] = int(movie["tmdbId"])
                    if movie.get("imdbId"):
                        ids["imdb"] = str(movie["imdbId"])

                    if watched_movies and any(
                        WatchListManager._item_matches(
                            wm,
                            media_types={"movie"},
                            title=movie.get("title"),
                            year=movie.get("year"),
                            ids=ids,
                        )
                        for wm in watched_movies
                    ):
                        skipped_watched += 1
                        continue

                    movie_candidates.append(
                        {
                            "title": str(movie.get("title") or "").strip(),
                            "media_type": "movie",
                            "year": movie.get("year"),
                            "ids": ids,
                        }
                    )
                if movie_candidates:
                    batch_added, batch_dups, batch_errors = self.watch_list_mgr.add_items_to_list(
                        list_id, movie_candidates
                    )
                    added_count += batch_added
                    skipped_duplicates += batch_dups
                    errors.extend(f"Radarr {msg}" for msg in batch_errors)
                succeeded_sources += 1
            except Exception as exc:
                failed_sources += 1
                errors.append(f"Radarr import failed: {exc}")

        if failed_sources and not succeeded_sources:
            overall_status = "error"
        elif failed_sources:
            overall_status = "partial"
        else:
            overall_status = "ok"

        return {
            "status": overall_status,
            "added_count": added_count,
            "skipped_duplicates": skipped_duplicates,
            "skipped_watched": skipped_watched,
            "skipped_tag": skipped_tag,
            "watched_filter_applied": watched_filter_applied,
            "errors": errors,
        }
