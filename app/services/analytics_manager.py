"""Personal Analytics statistics engine for Omniscrobble.

Aggregates viewing habits, cumulative watch time, solo vs. shared co-watching ratios,
multi-server platform distributions, and genre telemetry from events and stats,
powering the Statistics Hub and analytics exports.
"""

from __future__ import annotations

import collections
import datetime
import json
import logging
import re
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Optional

from app.clocks import Clock, resolve_clock
from app.config import Config
from app.services.retained_activity import visible_activity_rows

if TYPE_CHECKING:
    from app.services.event_store import EventStore

logger = logging.getLogger("omniscrobble.analytics_manager")


class AnalyticsManager:
    """Computes personal viewing telemetry, platform distributions, and viewing summaries."""

    # Event actions that represent a completed watch (legacy "scrobble" variants included)
    COMPLETED_WATCH_ACTIONS = frozenset({"mark_watched", "scrobble_stop", "manual_scrobble", "scrobble", "watched"})

    def __init__(
        self,
        events_file: Optional[Path] = None,
        stats_file: Optional[Path] = None,
        *,
        config: type[Config] = Config,
        clock: Clock | None = None,
        project_activity: Callable[[list[dict[str, Any]]], list[dict[str, Any]]] = list,
        event_store: EventStore | None = None,
    ):
        self._clock = resolve_clock(clock)
        self.config = config
        self.events_file = events_file or (Config.BASE_DIR / "data" / "events.json")
        self.stats_file = stats_file or (Config.BASE_DIR / "data" / "stats.json")
        self._project_activity = project_activity
        self.event_store: EventStore | None = event_store

    def _load_events(self) -> list[dict[str, Any]]:
        """Load activity events from SQLite event store when populated, else JSON."""
        if self.event_store is not None:
            try:
                if self.event_store.has_events():
                    return visible_activity_rows(self.event_store.load_events())
            except Exception as e:
                logger.warning(f"Could not load events from SQLite for analytics: {e}")
        if not self.events_file or not self.events_file.exists():
            return []
        try:
            with open(self.events_file, "r", encoding="utf-8") as f:
                return visible_activity_rows(json.load(f))
        except Exception as e:
            logger.warning(f"Could not load events for analytics: {e}")
            return []

    def _load_stats(self) -> dict[str, int]:
        """Load cumulative lifetime scrobble counters."""
        keys = ["total", "movies", "episodes", "ratings", "collections", "watch_minutes"]
        if not self.stats_file or not self.stats_file.exists():
            return {k: 0 for k in keys}
        try:
            with open(self.stats_file, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return {k: int(data.get(k, 0)) for k in keys}
        except Exception:
            pass
        return {k: 0 for k in keys}

    @staticmethod
    def _event_datetime(event: dict[str, Any]) -> Optional[datetime.datetime]:
        raw = event.get("timestamp")
        if not raw:
            return None
        try:
            value = datetime.datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        except ValueError:
            try:
                value = datetime.datetime.strptime(str(raw).split(".")[0], "%Y-%m-%d %H:%M:%S")
            except ValueError:
                return None
        if value.tzinfo:
            value = value.astimezone().replace(tzinfo=None)
        return value

    @staticmethod
    def _event_media_type(event: dict[str, Any]) -> str:
        raw_media = event.get("media_payload")
        media: dict[str, Any] = raw_media if isinstance(raw_media, dict) else {}
        value = str(event.get("type") or event.get("media_type") or media.get("media_type") or "").lower()
        if value:
            return value
        title = str(event.get("title", ""))
        return "episode" if event.get("show_title") or re.search(r"\s+[Ss]\d+([Ee]\d+)?", title) else "movie"

    @staticmethod
    def _event_is_cowatch(event: dict[str, Any]) -> bool:
        value = event.get("cowatch_status")
        if isinstance(value, dict):
            return value.get("synced") is True or (
                "eligible" in str(value.get("reason", "")).lower()
                and "ineligible" not in str(value.get("reason", "")).lower()
            )
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return "eligible" in value.lower() and "ineligible" not in value.lower()
        reason = str(event.get("cowatch_reason", "")).lower()
        return "eligible" in reason and "ineligible" not in reason

    @classmethod
    def _matches_export_filters(
        cls,
        event: dict[str, Any],
        *,
        start_date: Optional[datetime.date] = None,
        end_date: Optional[datetime.date] = None,
        profile: Optional[str] = None,
        media_type: Optional[str] = None,
        server: Optional[str] = None,
        tracker: Optional[str] = None,
        viewing: Optional[str] = None,
    ) -> bool:
        if profile and str(event.get("user") or "").casefold() != profile.casefold():
            return False
        if media_type and cls._event_media_type(event) != media_type.casefold():
            return False
        if server and str(event.get("server") or "").casefold() != server.casefold():
            return False
        if tracker:
            delivery = event.get("tracker_delivery")
            details = event.get("tracker_delivery_details")
            names = set(delivery) if isinstance(delivery, dict) else set()
            if isinstance(details, dict):
                names.update(str(name).split(" · ")[0].casefold() for name in details)
            if tracker.casefold() not in {str(name).casefold() for name in names}:
                return False
        if viewing:
            action = str(event.get("action", "")).lower().split(" (")[0].strip()
            if action not in cls.COMPLETED_WATCH_ACTIONS:
                return False
            if cls._event_is_cowatch(event) != (viewing.casefold() == "shared"):
                return False
        if start_date or end_date:
            timestamp = cls._event_datetime(event)
            if timestamp is None:
                return False
            if start_date and timestamp.date() < start_date:
                return False
            if end_date and timestamp.date() > end_date:
                return False
        return True

    def get_activity_export_rows(
        self,
        *,
        start_date: Optional[datetime.date] = None,
        end_date: Optional[datetime.date] = None,
        profile: Optional[str] = None,
        media_type: Optional[str] = None,
        server: Optional[str] = None,
        tracker: Optional[str] = None,
        viewing: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        """Return privacy-limited, normalized activity rows for export."""
        rows = []
        for event in self._project_activity(self._load_events()):
            if not isinstance(event, dict) or not self._matches_export_filters(
                event,
                start_date=start_date,
                end_date=end_date,
                profile=profile,
                media_type=media_type,
                server=server,
                tracker=tracker,
                viewing=viewing,
            ):
                continue
            rows.append(
                {
                    "operation_id": event.get("operation_id") or event.get("event_id") or "",
                    "timestamp": event.get("timestamp") or "",
                    "profile": event.get("user") or "",
                    "server": event.get("server") or "",
                    "action": event.get("action") or "",
                    "title": event.get("title") or "",
                    "media_type": self._event_media_type(event),
                    "progress": event.get("progress") or "",
                    "delivery_status": event.get("delivery_status") or "",
                    "tracker_delivery": event.get("tracker_delivery") or {},
                    "viewing": "shared" if self._event_is_cowatch(event) else "solo",
                    "player": event.get("player") or "",
                }
            )
        return rows

    @staticmethod
    def _extract_item_minutes(ev: dict[str, Any], media_type: str, action: str = "") -> int:
        """Extract actual watch minutes from event metadata or fall back to sensible averages."""
        raw_media_payload = ev.get("media_payload")
        media_payload: dict[str, Any] = raw_media_payload if isinstance(raw_media_payload, dict) else {}

        # A threshold stop may be recorded before the item's runtime is complete.
        # Prefer the media server's playhead; if it is missing, use logged progress.
        if action == "scrobble_stop":
            try:
                duration = float(ev.get("duration_ms") or media_payload.get("duration_ms") or 0)
                offset = ev.get("view_offset_ms")
                if duration > 0 and offset is not None and float(offset) > 0:
                    return max(1, round(min(float(offset), duration) / 60000.0))
                progress_raw = str(ev.get("progress", "")).rstrip("%")
                progress = float(progress_raw)
                if duration > 0 and 0 < progress < 100:
                    return max(1, round(duration * progress / 100.0 / 60000.0))
            except (ValueError, TypeError):
                pass

        # 1. Direct duration_ms
        dur_ms = ev.get("duration_ms")
        if not dur_ms:
            dur_ms = media_payload.get("duration_ms")

        if dur_ms is not None:
            try:
                val_ms = float(dur_ms)
                if val_ms > 0:
                    return max(1, round(val_ms / 60000.0))
            except (ValueError, TypeError):
                pass

        # 3. Generic 'duration' field (may be in ms, seconds, or minutes)
        dur = ev.get("duration")
        if not dur:
            dur = media_payload.get("duration")
        if dur is not None:
            try:
                val = float(dur)
                if val > 0:
                    if val >= 60000:
                        return max(1, round(val / 60000.0))
                    if val >= 1000:
                        return max(1, round(val / 60.0))
                    return max(1, round(val))
            except (ValueError, TypeError):
                pass

        # 4. Fallback defaults for legacy items lacking runtime metadata
        return 90 if media_type == "movie" else 35

    def get_summary(
        self,
        period: str = "all",
        year: Optional[int] = None,
        demo: bool = False,
        is_admin: bool = True,
        profile_username: Optional[str] = None,
        start_date: Optional[datetime.date] = None,
        end_date: Optional[datetime.date] = None,
        media_type_filter: Optional[str] = None,
        server_filter: Optional[str] = None,
        tracker_filter: Optional[str] = None,
        viewing_filter: Optional[str] = None,
    ) -> dict[str, Any]:
        """Compute aggregated watch analytics across a given time window or calendar year."""
        if demo:
            demo_devices = [
                {"device": "Living Room Apple TV", "hours": 86.0},
                {"device": "Bedroom Chromecast", "hours": 38.5},
                {"device": "Office Shield TV", "hours": 22.0},
            ]
            if not is_admin:
                demo_devices = [{"device": f"Player {i + 1}", "hours": d["hours"]} for i, d in enumerate(demo_devices)]
            return {
                "period": period,
                "total_watch_hours": 146.5,
                "total_watch_formatted": "146h 30m",
                "total_scrobbles": 182,
                "unique_titles": 46,
                "movies_watched": 42,
                "episodes_watched": 140,
                "ratings_submitted": 28,
                "solo_hours": 92.0,
                "cowatch_hours": 54.5,
                "cowatch_ratio_percent": 37,
                "server_distribution": {
                    "Plex": 68,
                    "Jellyfin": 24,
                    "Emby": 8,
                },
                "top_devices": demo_devices,
                "top_shows": [
                    {"show": "Severance", "episodes": 18, "hours": 16.5},
                    {"show": "Quantum Leap", "episodes": 16, "hours": 12.0},
                    {"show": "MacGyver", "episodes": 14, "hours": 10.5},
                    {"show": "House of the Dragon", "episodes": 12, "hours": 13.0},
                    {"show": "Succession", "episodes": 10, "hours": 10.5},
                ],
                "top_genres": [
                    {"genre": "Sci-Fi", "count": 48},
                    {"genre": "Drama", "count": 42},
                    {"genre": "Thriller", "count": 28},
                    {"genre": "Comedy", "count": 22},
                    {"genre": "Animation", "count": 14},
                ],
            }

        now = datetime.datetime.fromtimestamp(self._clock())
        retained_events = self._load_events()
        events = self._project_activity(retained_events)
        activity_filtered = len(events) != len(retained_events)
        stats = self._load_stats()
        filters_active = bool(
            profile_username
            or start_date
            or end_date
            or media_type_filter
            or server_filter
            or tracker_filter
            or viewing_filter
        )
        if filters_active:
            events = [
                event
                for event in events
                if isinstance(event, dict)
                and self._matches_export_filters(
                    event,
                    start_date=start_date,
                    end_date=end_date,
                    profile=profile_username,
                    media_type=media_type_filter,
                    server=server_filter,
                    tracker=tracker_filter,
                    viewing=viewing_filter,
                )
            ]
        if filters_active or activity_filtered:
            # Lifetime counters are global and cannot represent any filtered subset.
            stats = {key: 0 for key in stats}

        start_cutoff: Optional[datetime.datetime] = None
        if year is None and start_date is None and end_date is None:
            if period == "week":
                start_cutoff = now - datetime.timedelta(days=7)
            elif period == "month":
                start_cutoff = now - datetime.timedelta(days=30)
            elif period == "year":
                start_cutoff = now - datetime.timedelta(days=365)

        total_scrobbles = 0
        unique_titles_set: set[str] = set()
        movies_watched = 0
        episodes_watched = 0
        ratings_count = 0
        solo_mins = 0
        cowatch_mins = 0

        servers: collections.Counter[str] = collections.Counter()
        devices: collections.Counter[str] = collections.Counter()
        shows: collections.Counter[str] = collections.Counter()
        show_mins: collections.Counter[str] = collections.Counter()
        genres_counter: collections.Counter[str] = collections.Counter()
        pending_unscrobbles: collections.Counter[str] = collections.Counter()

        for ev in events:
            if not isinstance(ev, dict):
                continue

            ts_str = ev.get("timestamp")
            if ts_str:
                try:
                    clean_ts = str(ts_str).replace("Z", "+00:00")
                    try:
                        ev_time = datetime.datetime.fromisoformat(clean_ts)
                    except ValueError:
                        ev_time = datetime.datetime.strptime(str(ts_str).split(".")[0], "%Y-%m-%d %H:%M:%S")

                    if hasattr(ev_time, "tzinfo") and ev_time.tzinfo is not None:
                        ev_time = ev_time.replace(tzinfo=None)

                    if year is not None and ev_time.year != year:
                        continue
                    if start_cutoff and ev_time < start_cutoff:
                        continue
                except Exception:
                    pass

            action = str(ev.get("action", "")).lower()
            m_type = str(
                ev.get("type") or ev.get("media_type") or (ev.get("media_payload") or {}).get("media_type") or ""
            ).lower()
            title = str(ev.get("title", ""))

            if not m_type:
                if ev.get("show_title") or re.search(r"\s+[Ss]\d+([Ee]\d+)?", title):
                    m_type = "episode"
                else:
                    m_type = "movie"

            if "rate" in action or action == "rating":
                ratings_count += 1
                continue

            action_base = action.split(" (")[0].strip()

            # events.json is stored newest-first, so an unscrobble is seen before the older watch it undoes
            if action_base == "unscrobble":
                pending_unscrobbles[title.strip().lower()] += 1
                continue

            # Only completed watches count; start/pause/bypassed/collection events do not
            if action_base not in self.COMPLETED_WATCH_ACTIONS:
                continue

            if pending_unscrobbles[title.strip().lower()] > 0:
                pending_unscrobbles[title.strip().lower()] -= 1
                continue

            # Scrobbles / watch events
            total_scrobbles += 1
            if m_type == "movie":
                movies_watched += 1
                m_title = (ev.get("media_payload") or {}).get("title") or title
                clean_m_title = re.sub(r"\s*\(\d{4}\)$", "", m_title).strip()
                unique_titles_set.add(f"movie:{clean_m_title.lower()}")
            else:
                episodes_watched += 1

            item_mins = self._extract_item_minutes(ev, m_type, action_base)

            # Extract show title if episode using explicit field, metadata payload, or robust regex
            if m_type == "episode":
                show_name = ev.get("show_title")
                if not show_name:
                    media_pl = ev.get("media_payload") or {}
                    show_name = media_pl.get("show_title") or media_pl.get("grandparent_title")
                if not show_name:
                    match = re.search(r"\s+[Ss]\d+([Ee]\d+)?", title)
                    if match:
                        show_name = title[: match.start()].strip()
                    elif " - " in title:
                        show_name = title.split(" - ")[0].strip()
                    else:
                        show_name = title.strip()
                if show_name:
                    shows[show_name] += 1
                    show_mins[show_name] += item_mins
                    unique_titles_set.add(f"show:{show_name.lower().strip()}")

            # Co-watch classification (check synced or affirmative eligibility, avoiding 'ineligible' false-positives)
            cw = ev.get("cowatch_status")
            cw_reason = ev.get("cowatch_reason")
            is_cowatch = False
            if isinstance(cw, dict):
                if cw.get("synced") is True:
                    is_cowatch = True
                elif cw.get("reason"):
                    r_str = str(cw.get("reason")).lower()
                    if "eligible" in r_str and "ineligible" not in r_str:
                        is_cowatch = True
            elif isinstance(cw, bool):
                is_cowatch = cw
            elif isinstance(cw, str):
                r_str = cw.lower()
                if "eligible" in r_str and "ineligible" not in r_str:
                    is_cowatch = True

            if not is_cowatch and cw_reason:
                r_str = str(cw_reason).lower()
                if "eligible" in r_str and "ineligible" not in r_str:
                    is_cowatch = True
            if is_cowatch:
                cowatch_mins += item_mins
            else:
                solo_mins += item_mins

            # Server tracking from server property or payload details
            ev_server = ev.get("server")
            raw_details = str(ev.get("details", "")).lower()
            if ev_server:
                servers[str(ev_server).capitalize()] += 1
            elif "plex" in raw_details or "plex" in action:
                servers["Plex"] += 1
            elif "jellyfin" in raw_details or "jellyfin" in action:
                servers["Jellyfin"] += 1
            elif "emby" in raw_details or "emby" in action:
                servers["Emby"] += 1
            else:
                servers["Plex"] += 1

            # Player device tracking
            player = ev.get("player") or "Default Player"
            devices[player] += item_mins

            # Real genre extraction from event or media payload
            ev_genres = ev.get("genres") or (ev.get("media_payload") or {}).get("genres")
            if isinstance(ev_genres, list):
                for g in ev_genres:
                    if g:
                        genres_counter[str(g).strip()] += 1
            elif isinstance(ev_genres, str) and ev_genres:
                for g in ev_genres.split(","):
                    if g.strip():
                        genres_counter[g.strip()] += 1

        # Fallback to lifetime stats if events empty and period is all
        if (
            not filters_active
            and period == "all"
            and year is None
            and total_scrobbles == 0
            and stats.get("total", 0) > 0
        ):
            movies_watched = stats.get("movies", 0)
            episodes_watched = stats.get("episodes", 0)
            total_scrobbles = movies_watched + episodes_watched
            if stats.get("watch_minutes", 0) > 0:
                solo_mins = stats["watch_minutes"]
            else:
                solo_mins = (movies_watched * 90) + (episodes_watched * 35)
            ratings_count = stats.get("ratings", 0)
            servers["Plex"] = total_scrobbles

        total_watch_mins = solo_mins + cowatch_mins
        total_hours = round(total_watch_mins / 60.0, 1)
        h = int(total_watch_mins // 60)
        m = int(total_watch_mins % 60)

        cowatch_ratio = int(round((cowatch_mins / total_watch_mins * 100))) if total_watch_mins > 0 else 0
        total_server_counts = sum(servers.values()) or 1
        server_dist = (
            {s: int(round((count / total_server_counts) * 100)) for s, count in servers.items()}
            if servers
            else {"Plex": 100}
        )

        top_devs = [{"device": d, "hours": round(m / 60.0, 1)} for d, m in devices.most_common(5)]
        if not is_admin and not demo:
            top_devs = [{"device": f"Player {i + 1}", "hours": d["hours"]} for i, d in enumerate(top_devs)]

        top_sh = [
            {"show": s, "episodes": shows[s], "hours": round(show_mins[s] / 60.0, 1)} for s, _ in shows.most_common(5)
        ]
        top_genres = [{"genre": g, "count": count} for g, count in genres_counter.most_common(5)]

        return {
            "period": period,
            "total_watch_hours": total_hours,
            "total_watch_formatted": f"{h}h {m}m",
            "total_scrobbles": total_scrobbles,
            "unique_titles": len(unique_titles_set) if total_scrobbles > 0 else 0,
            "movies_watched": movies_watched,
            "episodes_watched": episodes_watched,
            "ratings_submitted": ratings_count,
            "solo_hours": round(solo_mins / 60.0, 1),
            "cowatch_hours": round(cowatch_mins / 60.0, 1),
            "cowatch_ratio_percent": cowatch_ratio,
            "server_distribution": server_dist,
            "top_devices": top_devs or [{"device": "Default Media Player", "hours": total_hours}],
            "top_shows": top_sh,
            "top_genres": top_genres,
        }

    def get_wrapped_summary(
        self,
        period: str = "month",
        *,
        year: int | None = None,
        month: int | None = None,
        profile_username: str | None = None,
        is_admin: bool = False,
        demo: bool = False,
    ) -> dict[str, Any]:
        """Compute privacy-shielded Monthly or Annual 'Wrapped' viewing summary."""
        import calendar

        norm_period = str(period or "month").strip().lower()
        if norm_period not in {"month", "year"}:
            raise ValueError("period must be 'month' or 'year'.")

        now_dt = datetime.datetime.fromtimestamp(self._clock())
        target_year = now_dt.year if year is None else int(year)
        if not (2000 <= target_year <= 2100):
            raise ValueError("year must be between 2000 and 2100.")
        target_month: int | None = None
        if norm_period == "month":
            target_month = now_dt.month if month is None else int(month)
            if not (1 <= target_month <= 12):
                raise ValueError("month must be between 1 and 12.")
            last_day = calendar.monthrange(target_year, target_month)[1]
            start_date = datetime.date(target_year, target_month, 1)
            end_date = datetime.date(target_year, target_month, last_day)
            label = start_date.strftime("%B %Y")
        else:
            start_date = datetime.date(target_year, 1, 1)
            end_date = datetime.date(target_year, 12, 31)
            label = str(target_year)

        if demo:
            scale = 12 if norm_period == "year" else 1
            return {
                "period": norm_period,
                "label": label,
                "start_date": start_date.isoformat(),
                "end_date": end_date.isoformat(),
                "profile": profile_username,
                "total_scrobbles": 24 * scale,
                "movies_watched": 6 * scale,
                "episodes_watched": 18 * scale,
                "ratings_count": 4 * scale,
                "watch_time_hours": round(25.0 * scale, 1),
                "watch_time_formatted": f"{25 * scale}h 0m",
                "cowatch_ratio_pct": 38,
                "solo_hours": round(15.5 * scale, 1),
                "cowatch_hours": round(9.5 * scale, 1),
                "top_movies": [
                    {"title": "Dune: Part Two", "count": 2 if norm_period == "year" else 1},
                    {"title": "Oppenheimer", "count": 1},
                    {"title": "Arrival", "count": 1},
                ],
                "top_shows": [
                    {"title": "Severance", "count": 6 * (2 if norm_period == "year" else 1)},
                    {"title": "Quantum Leap", "count": 5 * (2 if norm_period == "year" else 1)},
                    {"title": "Andor", "count": 4 * (2 if norm_period == "year" else 1)},
                ],
                "top_server": "Plex",
                "peak_day_of_week": "Saturday",
                "peak_hour": 21,
                "longest_streak_days": 9 if norm_period == "year" else 4,
            }

        summary = self.get_summary(
            period=norm_period,
            demo=False,
            is_admin=is_admin,
            profile_username=profile_username,
            start_date=start_date,
            end_date=end_date,
        )
        events = self._project_activity(self._load_events())
        movie_counts: collections.Counter[str] = collections.Counter()
        show_counts: collections.Counter[str] = collections.Counter()
        server_counts: collections.Counter[str] = collections.Counter()
        weekday_counts: collections.Counter[str] = collections.Counter()
        hour_counts: collections.Counter[int] = collections.Counter()
        active_dates: set[datetime.date] = set()
        pending_unscrobbles: collections.Counter[str] = collections.Counter()
        ratings_count = 0

        for ev in events:
            if profile_username and str(ev.get("user") or "").casefold() != profile_username.casefold():
                continue
            ev_dt = self._event_datetime(ev)
            if ev_dt is None:
                continue
            ev_date = ev_dt.date()
            if ev_date < start_date or ev_date > end_date:
                continue
            action = str(ev.get("action", "")).lower().split(" (")[0].strip()
            title = str(ev.get("title") or "").strip()
            if "rate" in action:
                ratings_count += 1
                continue
            if action == "unscrobble":
                pending_unscrobbles[title.lower()] += 1
                continue
            if action not in self.COMPLETED_WATCH_ACTIONS:
                continue
            if pending_unscrobbles[title.lower()] > 0:
                pending_unscrobbles[title.lower()] -= 1
                continue
            active_dates.add(ev_date)
            weekday_counts[ev_dt.strftime("%A")] += 1
            hour_counts[ev_dt.hour] += 1
            srv = str(ev.get("server") or "").strip().capitalize()
            if srv:
                server_counts[srv] += 1
            m_type = self._event_media_type(ev)
            if m_type == "movie":
                if title:
                    movie_counts[title] += 1
            else:
                show_name = str(ev.get("show_title") or "").strip()
                if not show_name and title:
                    show_name = re.split(r"\s+[Ss]\d+", title)[0].strip()
                if show_name:
                    show_counts[show_name] += 1

        longest_streak = 0
        if active_dates:
            sorted_dates = sorted(active_dates)
            streak = 1
            longest_streak = 1
            for prev_d, curr_d in zip(sorted_dates, sorted_dates[1:]):
                if (curr_d - prev_d).days == 1:
                    streak += 1
                    if streak > longest_streak:
                        longest_streak = streak
                else:
                    streak = 1

        return {
            "period": norm_period,
            "label": label,
            "start_date": start_date.isoformat(),
            "end_date": end_date.isoformat(),
            "profile": profile_username,
            "total_scrobbles": int(summary.get("total_scrobbles", 0)),
            "movies_watched": int(summary.get("movies_watched", 0)),
            "episodes_watched": int(summary.get("episodes_watched", 0)),
            "ratings_count": ratings_count,
            "watch_time_hours": summary.get("total_watch_hours", 0.0),
            "watch_time_formatted": summary.get("total_watch_formatted", "0h 0m"),
            "cowatch_ratio_pct": int(summary.get("cowatch_ratio_percent", 0)),
            "solo_hours": summary.get("solo_hours", 0.0),
            "cowatch_hours": summary.get("cowatch_hours", 0.0),
            "top_movies": [{"title": t, "count": c} for t, c in movie_counts.most_common(5)],
            "top_shows": [{"title": t, "count": c} for t, c in show_counts.most_common(5)],
            "top_server": server_counts.most_common(1)[0][0] if server_counts else None,
            "peak_day_of_week": weekday_counts.most_common(1)[0][0] if weekday_counts else None,
            "peak_hour": hour_counts.most_common(1)[0][0] if hour_counts else None,
            "longest_streak_days": longest_streak,
        }


@lru_cache(maxsize=1)
def _legacy_default() -> AnalyticsManager:
    """Construct the compatibility default only when explicitly requested."""
    Config.ensure_environment()
    return AnalyticsManager()


def __getattr__(name: str) -> Any:
    if name == "analytics_mgr":
        return _legacy_default()
    raise AttributeError(name)
