"""Aggregate Up Next episode progression and upcoming Sonarr/Radarr releases."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

from app.clocks import Clock, resolve_clock

if TYPE_CHECKING:
    from app.clients.radarr_client import RadarrClient
    from app.clients.sonarr_client import SonarrClient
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


class UpNextManager:
    """Computes Up Next episode suggestions and upcoming calendar releases."""

    def __init__(
        self,
        *,
        sonarr: SonarrClient | None = None,
        radarr: RadarrClient | None = None,
        watch_list_mgr: WatchListManager | None = None,
        project_activity: Callable[[list[dict[str, Any]]], list[dict[str, Any]]] | None = None,
        clock: Clock | None = None,
    ) -> None:
        self.sonarr = sonarr
        self.radarr = radarr
        self.watch_list_mgr = watch_list_mgr
        self._project_activity = project_activity or (lambda rows: list(rows))
        self._clock = resolve_clock(clock)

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
                "last_season": season,
                "last_episode": episode,
                "last_watched_code": f"S{season:02d}E{episode:02d}",
                "next_season": season,
                "next_episode": next_episode,
                "next_code": f"S{season:02d}E{next_episode:02d}",
                "last_watched_at": timestamp,
                "watch_lists": list(watch_lists.get(show_key, [])),
            }

        ordered = sorted(
            latest_by_show.values(),
            key=lambda row: str(row.get("last_watched_at") or ""),
            reverse=True,
        )
        return ordered[:limit]

    async def get_up_next(
        self,
        events: list[dict[str, Any]],
        *,
        days: int = 7,
        username: str | None = None,
        mask_private: bool = False,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        """Return Up Next episodes and upcoming Sonarr/Radarr releases."""
        window_days = max(1, min(int(days), 30))
        if mask_private:
            return {
                "up_next": [],
                "upcoming": [],
                "up_next_count": 0,
                "upcoming_count": 0,
                "masked": True,
                "sources": {"sonarr": False, "radarr": False},
                "days": window_days,
            }
        visible = self._project_activity(list(events))
        if username:
            target_user = username.strip().lower()
            visible = [ev for ev in visible if str(ev.get("user") or "").strip().lower() == target_user]

        watch_lists = self._watch_list_index(username=username)
        up_next = self._build_up_next(visible, watch_lists)

        now_dt = datetime.fromtimestamp(self._clock(), timezone.utc)
        start_iso = now_dt.date().isoformat()
        end_iso = (now_dt + timedelta(days=window_days)).date().isoformat()

        sonarr_configured = bool(self.sonarr and self.sonarr.is_configured)
        radarr_configured = bool(self.radarr and self.radarr.is_configured)

        upcoming: list[dict[str, Any]] = []
        if sonarr_configured and self.sonarr is not None:
            for ep in await self.sonarr.get_calendar(start_iso, end_iso, force_refresh=force_refresh):
                show_key = str(ep.get("series_title") or "").strip().lower()
                season = _positive_int(ep.get("season")) or 1
                episode = _positive_int(ep.get("episode")) or 1
                upcoming.append(
                    {
                        **ep,
                        "title": str(ep.get("series_title") or ep.get("episode_title") or ""),
                        "subtitle": (
                            f"S{season:02d}E{episode:02d}"
                            + (f" · {ep['episode_title']}" if ep.get("episode_title") else "")
                        ),
                        "date": str(ep.get("air_date") or ""),
                        "watch_lists": list(watch_lists.get(show_key, [])),
                    }
                )
        if radarr_configured and self.radarr is not None:
            for movie in await self.radarr.get_calendar(start_iso, end_iso, force_refresh=force_refresh):
                movie_key = str(movie.get("title") or "").strip().lower()
                year = movie.get("year")
                upcoming.append(
                    {
                        **movie,
                        "subtitle": str(year) if year else "Upcoming movie",
                        "date": str(movie.get("release_date") or ""),
                        "watch_lists": list(watch_lists.get(movie_key, [])),
                    }
                )

        upcoming.sort(key=lambda item: str(item.get("date") or "9999-12-31"))
        upcoming = upcoming[:20]

        sources = {"sonarr": sonarr_configured, "radarr": radarr_configured}
        return {
            "up_next": up_next,
            "upcoming": upcoming,
            "up_next_count": len(up_next),
            "upcoming_count": len(upcoming),
            "masked": False,
            "sources": sources,
            "days": window_days,
        }
