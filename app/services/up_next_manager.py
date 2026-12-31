"""Aggregate Up Next episode progression and upcoming Sonarr/Radarr releases."""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection, Mapping
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

from app.clocks import Clock, resolve_clock

if TYPE_CHECKING:
    from app.clients.emby_api_client import EmbyApiClient
    from app.clients.jellyfin_api_client import JellyfinApiClient
    from app.clients.plex_api_client import PlexApiClient
    from app.clients.radarr_client import RadarrClient
    from app.clients.sonarr_client import SonarrClient
    from app.clients.trakt_client import TraktClient
    from app.services.household_manager import HouseholdManager
    from app.services.incognito_manager import IncognitoManager
    from app.services.watch_list_manager import WatchListManager

logger = logging.getLogger("omniscrobble.up_next")

_WATCHED_ACTIONS = frozenset({"scrobble", "watched", "scrobbled", "sync_history", "manual_watched"})


def _positive_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _is_watched_event(event: dict[str, Any]) -> bool:
    action = str(event.get("action") or event.get("event") or "").strip().lower()
    if action in _WATCHED_ACTIONS or "scrobble" in action or "watched" in action:
        return True
    status = str(event.get("status") or event.get("delivery_status") or "").strip().lower()
    return status in {"scrobbled", "watched"}


def _clean_ids(raw: Mapping[str, Any] | None) -> dict[str, str]:
    cleaned: dict[str, str] = {}
    if not isinstance(raw, Mapping):
        return cleaned
    for key in ("imdb", "tmdb", "tvdb", "anilist", "mal"):
        val = raw.get(key)
        if val is not None and str(val).strip():
            cleaned[key] = str(val).strip()
    return cleaned


class UpNextManager:
    """Computes Up Next episode suggestions and upcoming calendar releases."""

    def __init__(
        self,
        *,
        sonarr: SonarrClient | None = None,
        radarr: RadarrClient | None = None,
        plex: PlexApiClient | None = None,
        jellyfin: JellyfinApiClient | None = None,
        emby: EmbyApiClient | None = None,
        trakt: TraktClient | None = None,
        household_mgr: HouseholdManager | None = None,
        incognito_mgr: IncognitoManager | None = None,
        watch_list_mgr: WatchListManager | None = None,
        project_activity: Callable[[list[dict[str, Any]]], list[dict[str, Any]]] | None = None,
        clock: Clock | None = None,
    ) -> None:
        self.sonarr = sonarr
        self.radarr = radarr
        self.plex = plex
        self.jellyfin = jellyfin
        self.emby = emby
        self.trakt = trakt
        self.household_mgr = household_mgr
        self.incognito_mgr = incognito_mgr
        self.watch_list_mgr = watch_list_mgr
        self._project_activity = project_activity or (lambda rows: list(rows))
        self._clock = resolve_clock(clock)
        self._notified_drops: list[str] = []

    def _is_incognito_excluded(
        self,
        *,
        media_kind: str,
        ids: Mapping[str, Any],
        season: int | None = None,
        episode: int | None = None,
        series_ids: Mapping[str, Any] | None = None,
    ) -> bool:
        if self.incognito_mgr is None:
            return False
        item_ids = _clean_ids(ids)
        parent_ids = _clean_ids(series_ids)
        if not item_ids and not parent_ids:
            return False
        try:
            matched = self.incognito_mgr.matching_exclusion_rule(
                item_ids,
                media_kind,
                season=season,
                episode=episode,
                series_ids=parent_ids or None,
            )
            return matched is not None
        except Exception as exc:
            logger.warning("Incognito exclusion check failed in Up Next; failing closed: %s", type(exc).__name__)
            return True

    def _is_cowatch_show(self, show_title: str, *, username: str | None = None) -> bool:
        if self.household_mgr is None or not show_title:
            return False
        if username:
            target_user = username.strip().lower()
            try:
                status = self.household_mgr.get_status()
                partner = str(status.get("co_watch_user") or "").strip().lower() if isinstance(status, dict) else ""
            except Exception:
                return False
            if not partner or target_user != partner:
                return False
        try:
            return bool(self.household_mgr.is_cowatch_show(show_title))
        except Exception as exc:
            logger.debug("Co-Watch check failed in Up Next: %s", type(exc).__name__)
            return False

    def _watch_list_index(self, username: str | None = None) -> dict[str, list[str]]:
        index: dict[str, list[str]] = {}
        if self.watch_list_mgr is None:
            return index
        target_user = username.strip().lower() if username else ""
        try:
            getter = getattr(self.watch_list_mgr, "list_watch_lists", None)
            if callable(getter):
                lists = getter()
            else:
                lists = self.watch_list_mgr._document.get("lists", [])
        except Exception as exc:
            logger.debug("Could not read watch lists for Up Next tags: %s", type(exc).__name__)
            return index
        if not isinstance(lists, list):
            return index
        for lst in lists:
            if not isinstance(lst, dict):
                continue
            if target_user:
                owner = str(lst.get("owner") or "").strip().lower()
                members_raw = lst.get("members")
                if isinstance(members_raw, dict):
                    member_names = {str(k).strip().lower() for k in members_raw}
                elif isinstance(members_raw, list):
                    member_names = {str(v).strip().lower() for v in members_raw}
                else:
                    member_names = set()
                if owner and owner != target_user and target_user not in member_names:
                    continue
            list_name = str(lst.get("name") or "").strip()
            if not list_name:
                continue
            for item in lst.get("items", []) or []:
                if not isinstance(item, dict):
                    continue
                title = str(item.get("title") or "").strip().lower()
                if title:
                    tags = index.setdefault(title, [])
                    if list_name not in tags:
                        tags.append(list_name)
        return index

    def _build_up_next(
        self,
        events: list[dict[str, Any]],
        watch_lists: dict[str, list[str]],
        *,
        limit: int = 12,
    ) -> list[dict[str, Any]]:
        latest_by_show: dict[str, dict[str, Any]] = {}
        for event in events:
            if not isinstance(event, dict) or not _is_watched_event(event):
                continue
            media_payload = event.get("media_payload")
            payload_dict = media_payload if isinstance(media_payload, dict) else {}
            ev_type = str(event.get("type") or payload_dict.get("media_type") or "").strip().lower()
            if ev_type != "episode":
                continue
            show_title = str(
                event.get("show_title") or payload_dict.get("show_title") or event.get("series_title") or ""
            ).strip()
            season = _positive_int(event.get("season") or payload_dict.get("season"))
            episode = _positive_int(event.get("episode") or payload_dict.get("episode"))
            if not show_title or season is None or episode is None:
                continue
            show_key = show_title.lower()
            timestamp = str(event.get("timestamp") or event.get("time") or "")
            existing = latest_by_show.get(show_key)
            if existing is not None:
                prev_ts = str(existing.get("last_watched_at") or "")
                prev_season = int(existing["last_season"])
                prev_ep = int(existing["last_episode"])
                if timestamp and prev_ts and timestamp < prev_ts:
                    continue
                if timestamp == prev_ts and (season, episode) <= (prev_season, prev_ep):
                    continue
            next_episode = episode + 1
            latest_by_show[show_key] = {
                "show_title": show_title,
                "episode_title": "",
                "last_season": season,
                "last_episode": episode,
                "last_watched_code": f"S{season:02d}E{episode:02d}",
                "next_season": season,
                "next_episode": next_episode,
                "next_code": f"S{season:02d}E{next_episode:02d}",
                "last_watched_at": timestamp,
                "available": False,
                "source": "history",
                "watch_lists": list(watch_lists.get(show_key, [])),
            }

        ordered = sorted(
            latest_by_show.values(),
            key=lambda row: str(row.get("last_watched_at") or ""),
            reverse=True,
        )
        return ordered[:limit]

    async def _build_server_up_next(
        self,
        watch_lists: dict[str, list[str]],
        *,
        limit: int = 12,
        force_refresh: bool = False,
    ) -> list[dict[str, Any]]:
        raw_items: list[dict[str, Any]] = []
        if self.plex is not None and self.plex.is_configured():
            raw_items.extend(await self.plex.get_on_deck(limit=limit * 2, force_refresh=force_refresh))
        if self.jellyfin is not None and self.jellyfin.is_configured():
            raw_items.extend(await self.jellyfin.get_next_up(limit=limit * 2, force_refresh=force_refresh))
        if self.emby is not None and self.emby.is_configured():
            raw_items.extend(await self.emby.get_next_up(limit=limit * 2, force_refresh=force_refresh))
        if not raw_items:
            return []

        deduped: dict[str, dict[str, Any]] = {}
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            show_title = str(item.get("show_title") or "").strip()
            season = _positive_int(item.get("season"))
            episode = _positive_int(item.get("episode"))
            if not show_title or season is None or episode is None:
                continue
            raw_ids = item.get("ids")
            ids_map = raw_ids if isinstance(raw_ids, Mapping) else {}
            if self._is_incognito_excluded(
                media_kind="episode",
                ids=ids_map,
                season=season,
                episode=episode,
                series_ids=None,
            ):
                continue
            show_key = show_title.lower()
            existing = deduped.get(show_key)
            if existing is not None:
                prev_pair = (int(existing["next_season"]), int(existing["next_episode"]))
                if (season, episode) >= prev_pair:
                    continue
            deduped[show_key] = {
                "show_title": show_title,
                "episode_title": str(item.get("episode_title") or "").strip(),
                "last_season": None,
                "last_episode": None,
                "last_watched_code": "",
                "next_season": season,
                "next_episode": episode,
                "next_code": f"S{season:02d}E{episode:02d}",
                "last_watched_at": str(item.get("last_watched_at") or ""),
                "available": True,
                "source": str(item.get("source") or "server"),
                "watch_lists": list(watch_lists.get(show_key, [])),
            }

        ordered = sorted(
            deduped.values(),
            key=lambda row: str(row.get("last_watched_at") or ""),
            reverse=True,
        )
        return ordered[:limit]

    async def _build_sonarr_up_next(
        self,
        events: list[dict[str, Any]],
        watch_lists: dict[str, list[str]],
        *,
        limit: int = 12,
        force_refresh: bool = False,
    ) -> tuple[bool, list[dict[str, Any]]]:
        if self.sonarr is None or not self.sonarr.is_configured:
            return False, []

        series_list = await self.sonarr.get_series()
        if not series_list:
            return False, []

        watched_by_show: dict[str, set[tuple[int, int]]] = {}
        show_meta: dict[str, dict[str, Any]] = {}
        for event in events:
            if not isinstance(event, dict) or not _is_watched_event(event):
                continue
            media_payload = event.get("media_payload")
            payload_dict = media_payload if isinstance(media_payload, dict) else {}
            ev_type = str(event.get("type") or payload_dict.get("media_type") or "").strip().lower()
            if ev_type != "episode":
                continue
            show_title = str(
                event.get("show_title") or payload_dict.get("show_title") or event.get("series_title") or ""
            ).strip()
            season = _positive_int(event.get("season") or payload_dict.get("season"))
            episode = _positive_int(event.get("episode") or payload_dict.get("episode"))
            if not show_title or season is None or episode is None:
                continue
            show_key = show_title.lower()
            watched_by_show.setdefault(show_key, set()).add((season, episode))
            timestamp = str(event.get("timestamp") or event.get("time") or "")
            existing = show_meta.get(show_key)
            if existing is None or (timestamp and timestamp >= str(existing.get("last_watched_at") or "")):
                show_meta[show_key] = {
                    "show_title": show_title,
                    "last_season": season,
                    "last_episode": episode,
                    "last_watched_code": f"S{season:02d}E{episode:02d}",
                    "last_watched_at": timestamp,
                    "tvdb_id": None,
                    "imdb_id": None,
                }

        if self.trakt is not None and self.trakt.is_enabled() and self.trakt.is_authenticated():
            try:
                trakt_shows = await self.trakt.get_watched_shows()
            except Exception as exc:
                logger.debug("Trakt watched shows fetch failed in Up Next: %s", type(exc).__name__)
                trakt_shows = []
            for entry in trakt_shows:
                if not isinstance(entry, dict):
                    continue
                show_obj = entry.get("show")
                if not isinstance(show_obj, dict):
                    continue
                show_title = str(show_obj.get("title") or "").strip()
                if not show_title:
                    continue
                show_key = show_title.lower()
                raw_ids = show_obj.get("ids")
                ids: dict[str, Any] = raw_ids if isinstance(raw_ids, dict) else {}
                ep_set = watched_by_show.setdefault(show_key, set())
                last_season: int | None = None
                last_episode: int | None = None
                for season_obj in entry.get("seasons", []) or []:
                    if not isinstance(season_obj, dict):
                        continue
                    s_num = _positive_int(season_obj.get("number"))
                    if s_num is None:
                        continue
                    for ep_obj in season_obj.get("episodes", []) or []:
                        if not isinstance(ep_obj, dict):
                            continue
                        e_num = _positive_int(ep_obj.get("number"))
                        if e_num is not None:
                            ep_set.add((s_num, e_num))
                            if (
                                last_season is None
                                or last_episode is None
                                or (s_num, e_num) > (last_season, last_episode)
                            ):
                                last_season, last_episode = s_num, e_num
                if not ep_set:
                    continue
                last_ts = str(entry.get("last_watched_at") or "")
                existing = show_meta.get(show_key)
                if existing is None or (last_ts and last_ts >= str(existing.get("last_watched_at") or "")):
                    show_meta[show_key] = {
                        "show_title": show_title,
                        "last_season": last_season,
                        "last_episode": last_episode,
                        "last_watched_code": (
                            f"S{last_season:02d}E{last_episode:02d}"
                            if last_season is not None and last_episode is not None
                            else ""
                        ),
                        "last_watched_at": last_ts,
                        "tvdb_id": str(ids.get("tvdb")) if ids.get("tvdb") else None,
                        "imdb_id": str(ids.get("imdb")) if ids.get("imdb") else None,
                    }

        if not show_meta:
            return False, []

        by_tvdb: dict[str, dict[str, Any]] = {}
        by_imdb: dict[str, dict[str, Any]] = {}
        by_title: dict[str, dict[str, Any]] = {}
        for series in series_list:
            if not isinstance(series, dict):
                continue
            if series.get("tvdb_id") is not None:
                by_tvdb[str(series["tvdb_id"])] = series
            if series.get("imdb_id"):
                by_imdb[str(series["imdb_id"]).lower()] = series
            title_val = str(series.get("title") or "").strip().lower()
            if title_val:
                by_title[title_val] = series

        ordered_shows = sorted(
            show_meta.items(),
            key=lambda pair: str(pair[1].get("last_watched_at") or ""),
            reverse=True,
        )

        matched_any = False
        series_lookups = 0
        max_series_lookups = limit * 2
        results: list[dict[str, Any]] = []
        for show_key, meta in ordered_shows:
            if len(results) >= limit or series_lookups >= max_series_lookups:
                break
            series_obj: dict[str, Any] | None = None
            if meta.get("tvdb_id"):
                series_obj = by_tvdb.get(str(meta["tvdb_id"]))
            if series_obj is None and meta.get("imdb_id"):
                series_obj = by_imdb.get(str(meta["imdb_id"]).lower())
            if series_obj is None:
                series_obj = by_title.get(show_key)
            if series_obj is None:
                continue
            series_id = _positive_int(series_obj.get("id"))
            if series_id is None:
                continue
            series_ids = {
                "tvdb": series_obj.get("tvdb_id"),
                "imdb": series_obj.get("imdb_id"),
            }
            if self._is_incognito_excluded(
                media_kind="episode",
                ids={},
                series_ids=series_ids,
            ):
                continue
            matched_any = True
            series_lookups += 1
            episodes = await self.sonarr.get_episodes(series_id, force_refresh=force_refresh)
            watched_set = watched_by_show.get(show_key, set())
            available_unwatched: list[tuple[int, int, dict[str, Any]]] = []
            for ep in episodes:
                if not isinstance(ep, dict) or not ep.get("has_file"):
                    continue
                s_num = _positive_int(ep.get("season"))
                e_num = _positive_int(ep.get("episode"))
                if s_num is None or e_num is None:
                    continue
                if (s_num, e_num) in watched_set:
                    continue
                if self._is_incognito_excluded(
                    media_kind="episode",
                    ids={},
                    season=s_num,
                    episode=e_num,
                    series_ids=series_ids,
                ):
                    continue
                available_unwatched.append((s_num, e_num, ep))
            if not available_unwatched:
                continue
            next_s, next_e, next_ep = min(available_unwatched, key=lambda t: (t[0], t[1]))
            results.append(
                {
                    "show_title": str(series_obj.get("title") or meta["show_title"]),
                    "episode_title": str(next_ep.get("title") or "").strip(),
                    "last_season": meta["last_season"],
                    "last_episode": meta["last_episode"],
                    "last_watched_code": meta["last_watched_code"],
                    "next_season": next_s,
                    "next_episode": next_e,
                    "next_code": f"S{next_s:02d}E{next_e:02d}",
                    "last_watched_at": meta["last_watched_at"],
                    "available": True,
                    "source": "sonarr",
                    "watch_lists": list(watch_lists.get(show_key, [])),
                }
            )
        return matched_any, results

    async def get_up_next(
        self,
        events: list[dict[str, Any]],
        *,
        days: int = 7,
        username: str | None = None,
        mask_private: bool = False,
        force_refresh: bool = False,
        hidden_shows: Collection[str] | None = None,
    ) -> dict[str, Any]:
        """Return Up Next episodes and upcoming Sonarr/Radarr releases."""
        window_days = max(1, min(int(days), 30))
        if mask_private:
            return {
                "up_next": [],
                "upcoming": [],
                "up_next_count": 0,
                "upcoming_count": 0,
                "hidden_shows": [],
                "hidden_count": 0,
                "masked": True,
                "sources": {
                    "sonarr": False,
                    "radarr": False,
                    "plex": False,
                    "jellyfin": False,
                    "emby": False,
                },
                "days": window_days,
            }
        visible = self._project_activity(list(events))
        if username:
            target_user = username.strip().lower()
            visible = [ev for ev in visible if str(ev.get("user") or "").strip().lower() == target_user]

        watch_lists = self._watch_list_index(username=username)
        if username:
            up_next = self._build_up_next(visible, watch_lists)
        else:
            up_next = await self._build_server_up_next(watch_lists, force_refresh=force_refresh)
            if not up_next:
                matched_sonarr, sonarr_up_next = await self._build_sonarr_up_next(
                    visible,
                    watch_lists,
                    force_refresh=force_refresh,
                )
                if matched_sonarr:
                    up_next = sonarr_up_next
                else:
                    up_next = self._build_up_next(visible, watch_lists)

        hidden_list = [str(title).strip() for title in (hidden_shows or []) if str(title).strip()]
        hidden_keys = {title.lower() for title in hidden_list}
        if hidden_keys:
            up_next = [row for row in up_next if str(row.get("show_title") or "").strip().lower() not in hidden_keys]

        for row in up_next:
            row["cowatch"] = self._is_cowatch_show(str(row.get("show_title") or ""), username=username)

        now_dt = datetime.fromtimestamp(self._clock(), timezone.utc)
        start_iso = now_dt.date().isoformat()
        end_iso = (now_dt + timedelta(days=window_days)).date().isoformat()

        sonarr_configured = bool(self.sonarr and self.sonarr.is_configured)
        radarr_configured = bool(self.radarr and self.radarr.is_configured)
        plex_configured = bool(self.plex and self.plex.is_configured())
        jellyfin_configured = bool(self.jellyfin and self.jellyfin.is_configured())
        emby_configured = bool(self.emby and self.emby.is_configured())

        upcoming: list[dict[str, Any]] = []
        if sonarr_configured and self.sonarr is not None:
            upcoming.extend(
                await self._get_sonarr_upcoming(
                    start_iso=start_iso,
                    end_iso=end_iso,
                    watch_lists=watch_lists,
                    username=username,
                    hidden_keys=hidden_keys,
                    force_refresh=force_refresh,
                )
            )
        if radarr_configured and self.radarr is not None:
            for movie in await self.radarr.get_calendar(start_iso, end_iso, force_refresh=force_refresh):
                if movie.get("monitored") is False or movie.get("has_file") is True:
                    continue
                if self._is_incognito_excluded(
                    media_kind="movie",
                    ids={"tmdb": movie.get("tmdb_id"), "imdb": movie.get("imdb_id")},
                ):
                    continue
                movie_key = str(movie.get("title") or "").strip().lower()
                year = movie.get("year")
                upcoming.append(
                    {
                        **movie,
                        "subtitle": str(year) if year else "Upcoming movie",
                        "date": str(movie.get("release_date") or ""),
                        "watch_lists": list(watch_lists.get(movie_key, [])),
                        "cowatch": False,
                    }
                )

        upcoming.sort(key=lambda item: str(item.get("date") or "9999-12-31"))
        upcoming = upcoming[:20]

        sources = {
            "sonarr": sonarr_configured,
            "radarr": radarr_configured,
            "plex": plex_configured,
            "jellyfin": jellyfin_configured,
            "emby": emby_configured,
        }
        return {
            "up_next": up_next,
            "upcoming": upcoming,
            "up_next_count": len(up_next),
            "upcoming_count": len(upcoming),
            "hidden_shows": hidden_list,
            "hidden_count": len(hidden_list),
            "masked": False,
            "sources": sources,
            "days": window_days,
        }

    async def _get_sonarr_upcoming(
        self,
        *,
        start_iso: str,
        end_iso: str,
        watch_lists: dict[str, list[str]],
        username: str | None = None,
        hidden_keys: set[str] | None = None,
        force_refresh: bool = False,
        raise_on_error: bool = False,
    ) -> list[dict[str, Any]]:
        """Fetch and filter Sonarr calendar episodes without UI truncation."""
        if self.sonarr is None or not self.sonarr.is_configured:
            return []
        excluded_shows = hidden_keys or set()
        if raise_on_error:
            calendar_items = await self.sonarr.get_calendar(
                start_iso, end_iso, force_refresh=force_refresh, raise_on_error=True
            )
        else:
            calendar_items = await self.sonarr.get_calendar(start_iso, end_iso, force_refresh=force_refresh)
        results: list[dict[str, Any]] = []
        for ep in calendar_items:
            if ep.get("monitored") is False or ep.get("has_file") is True:
                continue
            show_key = str(ep.get("series_title") or "").strip().lower()
            if show_key and show_key in excluded_shows:
                continue
            season = _positive_int(ep.get("season")) or 1
            episode = _positive_int(ep.get("episode")) or 1
            if self._is_incognito_excluded(
                media_kind="episode",
                ids={},
                season=season,
                episode=episode,
                series_ids={"tvdb": ep.get("tvdb_id"), "imdb": ep.get("imdb_id")},
            ):
                continue
            title_val = str(ep.get("series_title") or ep.get("episode_title") or "")
            results.append(
                {
                    **ep,
                    "title": title_val,
                    "subtitle": (
                        f"S{season:02d}E{episode:02d}"
                        + (f" • {ep['episode_title']}" if ep.get("episode_title") else "")
                    ),
                    "date": str(ep.get("air_date") or ""),
                    "watch_lists": list(watch_lists.get(show_key, [])),
                    "cowatch": self._is_cowatch_show(str(ep.get("series_title") or ""), username=username),
                }
            )
        return results

    async def check_and_notify_upcoming_drops(
        self,
        events: list[dict[str, Any]],
        *,
        notifier: Any,
        settings_mgr: Any = None,
        days: int = 1,
        force_refresh: bool = False,
        raise_on_error: bool = False,
    ) -> dict[str, Any]:
        """Notify once per upcoming season premiere or Co-Watch episode drop."""
        if notifier is None or not notifier._is_event_enabled(
            "notify_on_upcoming_drops", "NOTIFY_ON_UPCOMING_DROPS", False
        ):
            return {"status": "disabled", "checked": 0, "sent": 0, "skipped_duplicate": 0}

        if self.sonarr is None or not self.sonarr.is_configured:
            return {"status": "ok", "checked": 0, "sent": 0, "skipped_duplicate": 0}

        hidden_shows = (
            settings_mgr.get_up_next_hidden_shows()
            if settings_mgr is not None and hasattr(settings_mgr, "get_up_next_hidden_shows")
            else []
        )
        hidden_keys = {str(title).strip().lower() for title in hidden_shows if str(title).strip()}
        window_days = max(1, min(int(days), 30))
        now_dt = datetime.fromtimestamp(self._clock(), timezone.utc)
        start_iso = now_dt.date().isoformat()
        end_iso = (now_dt + timedelta(days=window_days)).date().isoformat()
        upcoming_items = await self._get_sonarr_upcoming(
            start_iso=start_iso,
            end_iso=end_iso,
            watch_lists={},
            hidden_keys=hidden_keys,
            force_refresh=force_refresh,
            raise_on_error=raise_on_error,
        )

        use_settings_store = settings_mgr is not None and hasattr(settings_mgr, "get_up_next_notified_drops")
        seen_keys: set[str] = (
            set(settings_mgr.get_up_next_notified_drops()) if use_settings_store else set(self._notified_drops)
        )

        qualifying: list[dict[str, Any]] = []
        for item in upcoming_items:
            show_key = str(item.get("series_title") or item.get("title") or "").strip().lower()
            if show_key and show_key in hidden_keys:
                continue
            ep_num = _positive_int(item.get("episode")) or 0
            is_premiere = ep_num == 1
            is_cowatch = bool(item.get("cowatch"))
            if is_premiere or is_cowatch:
                qualifying.append(item)

        sent_count = 0
        skipped_duplicate = 0
        for item in qualifying:
            season = _positive_int(item.get("season")) or 1
            episode = _positive_int(item.get("episode")) or 1
            series_key = item.get("tvdb_id") or str(item.get("series_title") or item.get("title") or "").strip().lower()
            drop_key = f"{series_key}:S{season:02d}E{episode:02d}"
            if drop_key in seen_keys:
                skipped_duplicate += 1
                continue
            delivered = await notifier.send_upcoming_drop_alert(
                title=str(item.get("title") or item.get("series_title") or "Upcoming episode"),
                subtitle=str(item.get("subtitle") or f"S{season:02d}E{episode:02d}"),
                air_date=str(item.get("date") or ""),
                is_premiere=episode == 1,
                is_cowatch=bool(item.get("cowatch")),
            )
            if delivered:
                sent_count += 1
                seen_keys.add(drop_key)
                if use_settings_store and hasattr(settings_mgr, "record_up_next_notified_drop"):
                    try:
                        settings_mgr.record_up_next_notified_drop(drop_key)
                    except Exception as exc:
                        logger.warning("Could not persist notified drop key: %s", type(exc).__name__)
                else:
                    if drop_key not in self._notified_drops:
                        self._notified_drops.append(drop_key)
                        del self._notified_drops[:-200]

        return {
            "status": "ok",
            "checked": len(qualifying),
            "sent": sent_count,
            "skipped_duplicate": skipped_duplicate,
        }
