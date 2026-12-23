"""Opt-in Plex, Jellyfin, and Emby active session polling fallback."""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, Protocol

from app.jellyfin_parser import _extract_provider_ids
from app.media_identity import identifier, mapping, normalize_plex_rating_key
from app.plex_parser import (
    ParsedMedia,
    _playback_milliseconds,
    _safe_plex_artwork_url,
    map_plex_audio,
    map_plex_audio_channels,
    map_plex_resolution,
    parse_plex_ids,
)
from app.services.playback_manager import measured_progress

if TYPE_CHECKING:
    from app.services.match_override_manager import MatchOverrideManager
    from app.services.playback_manager import PlaybackManager
    from app.services.settings_manager import SettingsManager

logger = logging.getLogger("omniscrobble.session_polling")

SUPPORTED_POLLING_SERVERS: tuple[str, ...] = ("plex", "jellyfin", "emby")
_YEAR_SUFFIX_RE = re.compile(r"^(?P<title>.+?)\s*\((?P<year>\d{4})\)\s*$")


class PlexSessionReader(Protocol):
    def is_configured(self) -> bool: ...
    async def get_raw_playback_sessions(self) -> tuple[str, list[dict[str, Any]]]: ...


class MediaBrowserSessionReader(Protocol):
    def is_configured(self) -> bool: ...
    async def get_active_sessions(self) -> tuple[str, list[dict[str, Any]]]: ...


SessionReader = PlexSessionReader | MediaBrowserSessionReader


@dataclass(frozen=True)
class PolledSession:
    """Normalized active playback session read from a media server API."""

    server_type: str
    server_id: str
    session_key: str
    state: str
    media: ParsedMedia


def _safe_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _ticks_to_ms(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, str, float)):
        return None
    try:
        ticks = int(value)
    except ValueError:
        return None
    return ticks // 10000 if ticks >= 0 else None


def _split_title_year(raw_title: str) -> tuple[str, int | None]:
    match = _YEAR_SUFFIX_RE.match(raw_title)
    if not match:
        return raw_title, None
    return match.group("title").strip(), int(match.group("year"))


def _is_allowed_polled_user(server_type: str, username: str, allowed_users: list[str] | tuple[str, ...]) -> bool:
    if not allowed_users:
        return True
    if server_type == "plex":
        return username in allowed_users
    return username.lower() in {user.lower() for user in allowed_users}


def _is_allowed_polled_library(
    library_title: str | None,
    allowed_libraries: list[str] | tuple[str, ...],
    excluded_libraries: list[str] | tuple[str, ...],
) -> bool:
    title = str(library_title or "").strip().lower()
    if not title:
        return True
    if excluded_libraries and any(title == ex.strip().lower() for ex in excluded_libraries if ex.strip()):
        return False
    if allowed_libraries and not any(title == al.strip().lower() for al in allowed_libraries if al.strip()):
        return False
    return True


def _build_session_key(
    server_type: str,
    server_id: str,
    username: str,
    player_slot: str,
    item_slot: str,
) -> str:
    return ":".join(
        [
            server_type,
            server_id,
            username.lower(),
            player_slot.lower() or "unknown",
            item_slot.lower() or "item",
        ]
    )


def _fallback_item_slot(
    media_type: str, title: str, show_title: str | None, season: int | None, episode: int | None
) -> str:
    if media_type == "episode":
        return f"ep|{show_title or ''}|{season}|{episode}|{title}"
    return f"movie|{title}"


def parse_plex_polled_session(row: dict[str, Any], server_id: str) -> PolledSession | None:
    """Normalize one Plex /status/sessions Metadata record into a PolledSession."""
    if not isinstance(row, dict):
        return None
    media_type = str(row.get("type") or "").strip().lower()
    if media_type not in {"movie", "episode"}:
        return None

    player = mapping(row.get("Player"))
    raw_state = str(player.get("state") or "").strip().lower()
    if raw_state in {"playing", "buffering"}:
        state = "playing"
    elif raw_state == "paused":
        state = "paused"
    else:
        return None

    user = mapping(row.get("User"))
    username = str(user.get("title") or user.get("username") or "").strip()
    if not username:
        user_id = str(user.get("id") or "").strip()
        if not user_id:
            return None
        username = f"plex_{user_id}"

    raw_title = str(row.get("title") or "").strip()
    if not raw_title:
        return None

    raw_duration_ms = _playback_milliseconds(row.get("duration"))
    duration_ms = raw_duration_ms if raw_duration_ms and raw_duration_ms > 0 else None
    raw_offset_ms = _playback_milliseconds(row.get("viewOffset"))
    measured = measured_progress(raw_offset_ms, duration_ms)
    view_offset_ms = raw_offset_ms if measured is not None else None
    progress = measured if measured is not None else 0.0

    guid_raw = row.get("Guid")
    guid_list: list[dict[str, str]] = (
        [item for item in guid_raw if isinstance(item, dict)] if isinstance(guid_raw, list) else []
    )
    modern_ids = parse_plex_ids(guid_list, "")
    ids = modern_ids or parse_plex_ids([], str(row.get("guid") or ""))
    plex_ids_scope: Literal["auto", "show", "episode"] = "auto"
    plex_show_ids: dict[str, Any] = {}
    if media_type == "episode":
        if modern_ids:
            plex_ids_scope = "episode"
        elif ids:
            plex_ids_scope = "show"
            plex_show_ids = dict(ids)
    rating_key = normalize_plex_rating_key(row.get("ratingKey"))

    show_title: str | None = None
    show_year: int | None = None
    season: int | None = None
    episode: int | None = None
    year = _safe_int(row.get("year"))
    title = raw_title

    if media_type == "episode":
        raw_show = str(row.get("grandparentTitle") or "").strip()
        clean_show, parsed_show_year = _split_title_year(raw_show)
        show_title = clean_show or raw_show
        show_year = _safe_int(row.get("grandparentYear")) or parsed_show_year
        season = _safe_int(row.get("parentIndex"))
        episode = _safe_int(row.get("index"))
    else:
        clean_movie, parsed_movie_year = _split_title_year(raw_title)
        if parsed_movie_year is not None and year is None:
            title = clean_movie
            year = parsed_movie_year

    player_id = identifier(player.get("machineIdentifier")) or identifier(player.get("uuid"))
    player_name = str(player.get("title") or player.get("product") or "Plex Client").strip()
    device_name = str(player.get("device") or player.get("platform") or player_name).strip()

    video_resolution: str | None = None
    audio_codec: str | None = None
    audio_channels: str | None = None
    file_path: str | None = None
    media_list = row.get("Media")
    if isinstance(media_list, list) and media_list and isinstance(media_list[0], dict):
        primary_media = media_list[0]
        video_resolution = map_plex_resolution(primary_media.get("videoResolution"))
        audio_codec = map_plex_audio(primary_media.get("audioCodec"))
        audio_channels = map_plex_audio_channels(primary_media.get("audioChannels"))
        parts = primary_media.get("Part")
        if isinstance(parts, list) and parts and isinstance(parts[0], dict):
            raw_file = str(parts[0].get("file") or "").strip()
            file_path = raw_file or None

    poster_url = _safe_plex_artwork_url(row.get("thumb"))
    backdrop_url = _safe_plex_artwork_url(row.get("art"))
    imdb_id = ids.get("imdb")
    if poster_url is None and imdb_id:
        poster_url = f"https://images.metahub.space/poster/small/{imdb_id}/img"
    if backdrop_url is None and imdb_id:
        backdrop_url = f"https://images.metahub.space/background/medium/{imdb_id}/img"

    session_meta = mapping(row.get("Session"))
    raw_payload: dict[str, Any] = {
        "Server": {"uuid": server_id},
        "Account": {"id": user.get("id"), "title": username},
        "Player": {
            "uuid": player_id,
            "title": player_name,
        },
    }
    if session_meta:
        raw_payload["Session"] = {"id": session_meta.get("id")}

    library_section_title = str(row.get("librarySectionTitle") or "").strip() or None
    parsed = ParsedMedia(
        event="media.play" if state == "playing" else "media.pause",
        username=username,
        media_type=media_type,
        title=title,
        show_title=show_title,
        show_year=show_year,
        season=season,
        episode=episode,
        year=year,
        progress=progress,
        duration_ms=duration_ms,
        view_offset_ms=view_offset_ms,
        player=player_name,
        device=device_name,
        video_resolution=video_resolution,
        audio_codec=audio_codec,
        audio_channels=audio_channels,
        library_section_title=library_section_title,
        server_type="plex",
        rating_key=rating_key,
        file_path=file_path,
        poster_url=poster_url,
        backdrop_url=backdrop_url,
        ids=ids,
        show_ids=plex_show_ids,
        ids_scope=plex_ids_scope,
        raw_payload=raw_payload,
    )
    session_key = _build_session_key(
        "plex",
        server_id,
        username,
        player_id or player_name,
        rating_key or _fallback_item_slot(media_type, title, show_title, season, episode),
    )
    return PolledSession(
        server_type="plex",
        server_id=server_id,
        session_key=session_key,
        state=state,
        media=parsed,
    )


def parse_mediabrowser_polled_session(
    row: dict[str, Any],
    server_type: str,
    server_id: str,
) -> PolledSession | None:
    """Normalize one Jellyfin or Emby /Sessions record into a PolledSession."""
    if not isinstance(row, dict):
        return None
    item = row.get("NowPlayingItem")
    if not isinstance(item, dict) or not item:
        return None

    item_type = str(item.get("Type") or "").strip().lower()
    if item_type not in {"movie", "episode"}:
        return None

    play_state = mapping(row.get("PlayState"))
    state = "paused" if bool(play_state.get("IsPaused", False)) else "playing"

    user_id = str(row.get("UserId") or "").strip()
    username = str(row.get("UserName") or "").strip() or (f"{server_type}_{user_id}" if user_id else "")
    if not username:
        return None

    raw_title = str(item.get("Name") or "").strip()
    if not raw_title:
        return None

    raw_duration_ms = _ticks_to_ms(item.get("RunTimeTicks"))
    duration_ms = raw_duration_ms if raw_duration_ms and raw_duration_ms > 0 else None
    raw_offset_ms = _ticks_to_ms(play_state.get("PositionTicks"))
    measured = measured_progress(raw_offset_ms, duration_ms)
    view_offset_ms = raw_offset_ms if measured is not None else None
    progress = measured if measured is not None else 0.0

    raw_provider_ids = item.get("ProviderIds")
    provider_ids: dict[str, Any] = raw_provider_ids if isinstance(raw_provider_ids, dict) else {}
    ids = _extract_provider_ids(provider_ids, item)
    raw_series_ids = item.get("SeriesProviderIds")
    mb_show_ids = (
        _extract_provider_ids(raw_series_ids, {}) if item_type == "episode" and isinstance(raw_series_ids, dict) else {}
    )
    mb_ids_scope: Literal["auto", "show", "episode"] = "episode" if item_type == "episode" else "auto"
    item_id = str(item.get("Id") or "").strip() or None

    show_title: str | None = None
    show_year: int | None = None
    season: int | None = None
    episode: int | None = None
    year = _safe_int(item.get("ProductionYear"))
    title = raw_title

    if item_type == "episode":
        raw_show = str(item.get("SeriesName") or "").strip()
        clean_show, parsed_show_year = _split_title_year(raw_show)
        show_title = clean_show or raw_show
        show_year = _safe_int(item.get("SeriesProductionYear")) or parsed_show_year
        season = _safe_int(item.get("ParentIndexNumber"))
        episode = _safe_int(item.get("IndexNumber"))
    else:
        clean_movie, parsed_movie_year = _split_title_year(raw_title)
        if parsed_movie_year is not None and year is None:
            title = clean_movie
            year = parsed_movie_year

    device_id = str(row.get("DeviceId") or "").strip()
    device_name = str(row.get("DeviceName") or "").strip()
    client_name = str(
        row.get("Client") or row.get("ApplicationName") or device_name or f"{server_type.title()} Client"
    ).strip()
    play_session_id = str(row.get("PlaySessionId") or play_state.get("PlaySessionId") or "").strip()
    file_path = str(item.get("Path") or "").strip() or None
    library_section_title = str(item.get("LibraryName") or row.get("LibraryName") or "").strip() or None

    imdb_id = ids.get("imdb")
    poster_url = f"https://images.metahub.space/poster/small/{imdb_id}/img" if imdb_id else None
    backdrop_url = f"https://images.metahub.space/background/medium/{imdb_id}/img" if imdb_id else None

    raw_payload: dict[str, Any] = {
        "ServerId": server_id,
        "UserId": user_id,
        "DeviceId": device_id,
        "PlaySessionId": play_session_id,
    }
    parsed = ParsedMedia(
        event="media.play" if state == "playing" else "media.pause",
        username=username,
        media_type=item_type,
        title=title,
        show_title=show_title,
        show_year=show_year,
        season=season,
        episode=episode,
        year=year,
        progress=progress,
        duration_ms=duration_ms,
        view_offset_ms=view_offset_ms,
        player=client_name,
        device=device_name or client_name,
        library_section_title=library_section_title,
        server_type=server_type,
        rating_key=item_id,
        file_path=file_path,
        poster_url=poster_url,
        backdrop_url=backdrop_url,
        ids=ids,
        show_ids=mb_show_ids,
        ids_scope=mb_ids_scope,
        raw_payload=raw_payload,
    )
    session_key = _build_session_key(
        server_type,
        server_id,
        username,
        device_id or device_name or client_name,
        item_id or _fallback_item_slot(item_type, title, show_title, season, episode),
    )
    return PolledSession(
        server_type=server_type,
        server_id=server_id,
        session_key=session_key,
        state=state,
        media=parsed,
    )


class SessionPollingWorker:
    """Poll configured media servers and dispatch normalized transition events."""

    def __init__(
        self,
        *,
        settings_mgr: SettingsManager,
        playback_mgr: PlaybackManager,
        process_media_event: Callable[[ParsedMedia, str], Awaitable[dict[str, Any]]],
        clients_getter: Callable[[], dict[str, SessionReader]],
        log_sanitizer: Callable[[str], str] | None = None,
        match_override_mgr: MatchOverrideManager | None = None,
    ) -> None:
        self.settings_mgr = settings_mgr
        self.playback_mgr = playback_mgr
        self.process_media_event = process_media_event
        self.clients_getter = clients_getter
        self.log_sanitizer = log_sanitizer or (lambda text: text)
        self.match_override_mgr = match_override_mgr
        self.tracked_sessions: dict[str, dict[str, PolledSession]] = {
            server: {} for server in SUPPORTED_POLLING_SERVERS
        }
        self._scrobbled_keys: dict[str, set[str]] = {server: set() for server in SUPPORTED_POLLING_SERVERS}
        self.state: dict[str, Any] = {
            "enabled": False,
            "last_error": None,
            "server_errors": {},
            "active_polled_sessions": 0,
        }

    def clear_server_state(self, server_type: str) -> None:
        """Clear tracked poll state for one server without emitting synthetic stops."""
        if server_type in self.tracked_sessions:
            self.tracked_sessions[server_type].clear()
        if server_type in self._scrobbled_keys:
            self._scrobbled_keys[server_type].clear()
        server_errors = self.state.get("server_errors")
        if isinstance(server_errors, dict):
            server_errors.pop(server_type, None)

    def clear_all_state(self) -> None:
        """Clear tracked poll state for all servers."""
        for server_type in SUPPORTED_POLLING_SERVERS:
            self.clear_server_state(server_type)
        self.state["active_polled_sessions"] = 0

    def _matching_playback_session(self, media: ParsedMedia) -> dict[str, Any] | None:
        return self.playback_mgr.get_matching_session(media)

    async def _dispatch_event(
        self,
        media: ParsedMedia,
        endpoint_name: str,
        server_type: str,
        errors: dict[str, str],
    ) -> dict[str, Any] | None:
        try:
            result = await self.process_media_event(media, endpoint_name)
            return result if isinstance(result, dict) else None
        except Exception as exc:
            msg = self.log_sanitizer(f"Session polling dispatch failed for {server_type} ({media.event}): {exc}")
            logger.warning(msg)
            errors[server_type] = msg
            server_errors = self.state.setdefault("server_errors", {})
            if isinstance(server_errors, dict):
                server_errors[server_type] = msg
            self.state["last_error"] = msg
            return None

    async def poll_once(self) -> dict[str, Any]:
        """Execute one polling pass across enabled, configured media servers."""
        cfg = self.settings_mgr.get_session_polling_settings()
        enabled = bool(cfg.get("enabled", False))
        self.state["enabled"] = enabled
        if not enabled:
            self.clear_all_state()
            self.state["last_error"] = None
            return {"enabled": False, "polled": [], "errors": {}}

        servers_cfg = cfg.get("servers") or {}
        clients = self.clients_getter()
        polled_servers: list[str] = []
        errors: dict[str, str] = {}
        server_errors = self.state.setdefault("server_errors", {})

        for server_type in SUPPORTED_POLLING_SERVERS:
            if not bool(servers_cfg.get(server_type, True)):
                self.clear_server_state(server_type)
                continue
            client = clients.get(server_type)
            if client is None or not client.is_configured():
                self.clear_server_state(server_type)
                continue
            try:
                if server_type == "plex":
                    plex_client: PlexSessionReader = client  # type: ignore[assignment]
                    server_id, rows = await plex_client.get_raw_playback_sessions()
                    sessions = [
                        parsed for row in rows if (parsed := parse_plex_polled_session(row, server_id)) is not None
                    ]
                else:
                    mb_client: MediaBrowserSessionReader = client  # type: ignore[assignment]
                    server_id, rows = await mb_client.get_active_sessions()
                    sessions = [
                        parsed
                        for row in rows
                        if (parsed := parse_mediabrowser_polled_session(row, server_type, server_id)) is not None
                    ]
            except Exception as exc:
                msg = self.log_sanitizer(f"Session polling failed for {server_type}: {exc}")
                logger.warning(msg)
                errors[server_type] = msg
                server_errors[server_type] = msg
                self.state["last_error"] = msg
                continue

            server_errors.pop(server_type, None)
            if self.match_override_mgr is not None:
                enriched_sessions: list[PolledSession] = []
                for session in sessions:
                    enriched_media, _ = self.match_override_mgr.apply_to_media(session.media, record_hit=False)
                    enriched_sessions.append(
                        PolledSession(
                            server_type=session.server_type,
                            server_id=session.server_id,
                            session_key=session.session_key,
                            state=session.state,
                            media=enriched_media,
                        )
                    )
                sessions = enriched_sessions
            await self.reconcile_server_sessions(server_type, sessions, errors=errors)
            polled_servers.append(server_type)

        self.state["active_polled_sessions"] = sum(len(v) for v in self.tracked_sessions.values())
        if not errors:
            self.state["last_error"] = None
        return {"enabled": True, "polled": polled_servers, "errors": errors}

    async def reconcile_server_sessions(
        self,
        server_type: str,
        polled: list[PolledSession],
        *,
        errors: dict[str, str] | None = None,
    ) -> None:
        """Diff consecutive snapshots and emit normalized transition events."""
        dispatch_errors = errors if errors is not None else {}
        config = self.settings_mgr.config
        allowed_users = self.settings_mgr.get_allowed_users()
        allowed_libraries = self.settings_mgr.get_allowed_libraries()
        excluded_libraries = list(getattr(config, "EXCLUDED_LIBRARIES", ()) or ())
        watched_only_mode = self.settings_mgr.get_scrobble_mode() == "watched_only"
        tracked = self.tracked_sessions[server_type]
        scrobbled_keys = self._scrobbled_keys[server_type]
        current_map: dict[str, PolledSession] = {
            session.session_key: session
            for session in polled
            if _is_allowed_polled_user(server_type, session.media.username, allowed_users)
            and _is_allowed_polled_library(session.media.library_section_title, allowed_libraries, excluded_libraries)
        }
        endpoint_name = f"poll_{server_type}"

        # Emit disappeared stops first so rapid item switches on one player end cleanly.
        disappeared_keys = [key for key in tracked if key not in current_map]
        for prev_key in disappeared_keys:
            disappeared_session = tracked.pop(prev_key)
            scrobbled_keys.discard(prev_key)
            matched_pb = self._matching_playback_session(disappeared_session.media)
            if matched_pb is not None:
                stop_updates: dict[str, Any] = {"event": "media.stop"}
                pb_offset = matched_pb.get("observed_offset_ms")
                pb_duration = matched_pb.get("duration_ms") or disappeared_session.media.duration_ms
                pb_progress = measured_progress(pb_offset, pb_duration)
                if pb_progress is not None and pb_progress > disappeared_session.media.progress:
                    stop_updates.update(
                        {
                            "view_offset_ms": pb_offset,
                            "duration_ms": pb_duration,
                            "progress": pb_progress,
                        }
                    )
                stop_media = disappeared_session.media.model_copy(update=stop_updates)
                await self._dispatch_event(stop_media, endpoint_name, server_type, dispatch_errors)

        for cur_key, cur_session in current_map.items():
            prev_session = tracked.get(cur_key)
            matched_pb = self._matching_playback_session(cur_session.media)
            tracked[cur_key] = cur_session

            if prev_session is None:
                if matched_pb is not None:
                    pb_state = str(matched_pb.get("state") or "")
                    if pb_state and pb_state != cur_session.state:
                        delta_event = "media.pause" if cur_session.state == "paused" else "media.resume"
                        await self._dispatch_event(
                            cur_session.media.model_copy(update={"event": delta_event}),
                            endpoint_name,
                            server_type,
                            dispatch_errors,
                        )
                    else:
                        self.playback_mgr.refresh_polled_progress(cur_session.media)
                else:
                    await self._dispatch_event(cur_session.media, endpoint_name, server_type, dispatch_errors)
                    matched_pb = self._matching_playback_session(cur_session.media)
            else:
                effective_prev_state = (
                    str(matched_pb.get("state") or prev_session.state) if matched_pb is not None else prev_session.state
                )
                if cur_session.state != effective_prev_state:
                    delta_event = "media.pause" if cur_session.state == "paused" else "media.resume"
                    await self._dispatch_event(
                        cur_session.media.model_copy(update={"event": delta_event}),
                        endpoint_name,
                        server_type,
                        dispatch_errors,
                    )
                    matched_pb = self._matching_playback_session(cur_session.media)
                elif matched_pb is not None:
                    self.playback_mgr.refresh_polled_progress(cur_session.media)

            threshold = float(self.settings_mgr.get_effective_threshold(cur_session.media.media_type))
            at_threshold = bool(
                cur_session.media.duration_ms
                and cur_session.media.duration_ms > 0
                and cur_session.media.progress >= threshold
            )
            has_claim = self.playback_mgr.has_completion_claim(cur_session.media)
            if (
                at_threshold
                and (matched_pb is not None or watched_only_mode)
                and cur_key not in scrobbled_keys
                and not has_claim
            ):
                dispatch_result = await self._dispatch_event(
                    cur_session.media.model_copy(update={"event": "media.scrobble"}),
                    endpoint_name,
                    server_type,
                    dispatch_errors,
                )
                status = str(dispatch_result.get("status") or "") if isinstance(dispatch_result, dict) else ""
                if (
                    dispatch_result is not None
                    and status not in {"deferred", "error"}
                    or self.playback_mgr.has_completion_claim(cur_session.media)
                ):
                    scrobbled_keys.add(cur_key)
            elif has_claim:
                scrobbled_keys.add(cur_key)
