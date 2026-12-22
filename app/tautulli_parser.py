"""Parse Tautulli webhook JSON payloads into normalized ParsedMedia records."""

from __future__ import annotations

import logging
from typing import Any, Literal, Optional

from app.media_identity import normalize_plex_rating_key
from app.plex_parser import ParsedMedia, _safe_plex_artwork_url

logger = logging.getLogger("tautulli_parser")

_EVENT_MAP: dict[str, str] = {
    "play": "media.play",
    "playback_start": "media.play",
    "media.play": "media.play",
    "started": "media.play",
    "pause": "media.pause",
    "playback_pause": "media.pause",
    "media.pause": "media.pause",
    "paused": "media.pause",
    "resume": "media.resume",
    "playback_resume": "media.resume",
    "media.resume": "media.resume",
    "resumed": "media.resume",
    "stop": "media.stop",
    "playback_stop": "media.stop",
    "media.stop": "media.stop",
    "stopped": "media.stop",
    "watched": "media.scrobble",
    "scrobble": "media.scrobble",
    "playback_watched": "media.scrobble",
    "media.scrobble": "media.scrobble",
    "rate": "media.rate",
    "rating": "media.rate",
    "user_rating": "media.rate",
    "media.rate": "media.rate",
    "created": "library.new",
    "recently_added": "library.new",
    "library.new": "library.new",
}

_PROVIDER_PREFIXES: tuple[str, ...] = ("imdb://", "tmdb://", "tvdb://", "anilist://", "mal://")
_PROVIDER_KEYS: tuple[str, ...] = ("imdb", "tmdb", "tvdb", "anilist", "mal")


def _clean_text(value: Any) -> str:
    if value is None or isinstance(value, bool):
        return ""
    text = str(value).strip()
    if not text or text.lower() in {"none", "null"}:
        return ""
    if len(text) >= 3 and text.startswith("{") and text.endswith("}"):
        return ""
    return text


def _clean_id(provider: str, value: Any) -> str | int | None:
    text = _clean_text(value)
    if not text:
        return None
    lowered = text.lower()
    for prefix in _PROVIDER_PREFIXES:
        if lowered.startswith(prefix):
            text = _clean_text(text[len(prefix) :])
            break
    if not text:
        return None
    if provider == "imdb":
        return text.lower()
    if text.isascii() and text.isdigit():
        return int(text)
    return text


def _extract_ids(payload: dict[str, Any], *, prefix: str = "", nested_keys: tuple[str, ...] = ()) -> dict[str, Any]:
    ids: dict[str, Any] = {}
    for nested_key in nested_keys:
        nested = payload.get(nested_key)
        if isinstance(nested, dict):
            for provider in _PROVIDER_KEYS:
                val = _clean_id(provider, nested.get(provider))
                if val is not None:
                    ids[provider] = val
    for provider in _PROVIDER_KEYS:
        for key in (f"{prefix}{provider}_id", f"{prefix}{provider}"):
            val = _clean_id(provider, payload.get(key))
            if val is not None:
                ids[provider] = val
    return ids


def _safe_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return int(float(text))
    except ValueError:
        return None


def _safe_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def parse_tautulli_webhook(
    payload: dict[str, Any],
    allowed_users: Optional[list[str]] = None,
    allowed_libraries: Optional[list[str]] = None,
    excluded_libraries: Optional[list[str]] = None,
) -> Optional[ParsedMedia]:
    """Parse a Tautulli JSON webhook payload into a standardized ParsedMedia object."""
    if not isinstance(payload, dict):
        return None

    raw_event = _clean_text(payload.get("action") or payload.get("event") or payload.get("trigger")).lower()
    if not raw_event or raw_event not in _EVENT_MAP:
        logger.debug("Ignoring unhandled Tautulli event.")
        return None
    event = _EVENT_MAP[raw_event]

    username = _clean_text(payload.get("username") or payload.get("user")) or "default"
    if allowed_users and username.lower() not in [u.lower() for u in allowed_users]:
        logger.info("Ignoring Tautulli event from a user outside the allowed list.")
        return None

    raw_type = _clean_text(payload.get("media_type") or payload.get("type")).lower()
    if raw_type == "movie":
        media_type = "movie"
    elif raw_type == "episode":
        media_type = "episode"
    elif raw_type in ("show", "series"):
        media_type = "show"
    else:
        logger.debug("Ignoring unsupported Tautulli media type.")
        return None

    library_name = _clean_text(
        payload.get("library_name") or payload.get("library_section_title") or payload.get("section_name")
    )
    if allowed_libraries and library_name:
        if library_name.lower() not in [lib.lower() for lib in allowed_libraries]:
            logger.info("Ignoring Tautulli event from a library outside the allowed list.")
            return None
    if excluded_libraries and library_name:
        if library_name.lower() in [lib.lower() for lib in excluded_libraries]:
            logger.info("Ignoring Tautulli event from an excluded library.")
            return None

    year = _safe_int(payload.get("year"))
    show_title: Optional[str] = None
    show_year: Optional[int] = None
    season: Optional[int] = None
    episode: Optional[int] = None

    if media_type == "episode":
        show_title = _clean_text(
            payload.get("show_name") or payload.get("grandparent_title") or payload.get("show_title")
        )
        title = _clean_text(payload.get("episode_name") or payload.get("title"))
        # Never fall back from show_year to episode year.
        show_year = _safe_int(payload.get("show_year") or payload.get("grandparent_year") or payload.get("series_year"))
        season = _safe_int(payload.get("season_num") or payload.get("season_num00") or payload.get("season"))
        episode = _safe_int(payload.get("episode_num") or payload.get("episode_num00") or payload.get("episode"))
    else:
        title = _clean_text(payload.get("title") or payload.get("show_name"))

    if not title and not show_title:
        return None

    ids = _extract_ids(payload, prefix="", nested_keys=("ids",))
    show_ids: dict[str, Any] = {}
    if media_type == "episode":
        show_ids = _extract_ids(payload, prefix="show_", nested_keys=("show_ids", "series_ids"))
        gp_ids = _extract_ids(payload, prefix="grandparent_")
        for key, value in gp_ids.items():
            show_ids.setdefault(key, value)
        if ids:
            ids_scope: Literal["auto", "show", "episode"] = "episode"
        elif show_ids:
            ids_scope = "show"
        else:
            ids_scope = "auto"
    else:
        ids_scope = "auto"

    duration_ms = _safe_int(payload.get("duration_ms"))
    if duration_ms is None:
        raw_dur = _safe_int(payload.get("duration"))
        if raw_dur is not None and raw_dur > 0:
            duration_ms = raw_dur * 60_000 if raw_dur <= 600 else raw_dur

    view_offset_ms = _safe_int(payload.get("view_offset_ms"))
    if view_offset_ms is None:
        raw_offset = _safe_int(payload.get("view_offset"))
        if raw_offset is not None and raw_offset >= 0:
            view_offset_ms = raw_offset

    parsed_progress = _safe_float(payload.get("progress_percent") or payload.get("progress"))
    if parsed_progress is not None:
        progress = min(100.0, max(0.0, parsed_progress))
    elif duration_ms and duration_ms > 0 and view_offset_ms is not None:
        progress = min(100.0, max(0.0, (float(view_offset_ms) / float(duration_ms)) * 100.0))
    else:
        progress = 100.0 if event == "media.scrobble" else 0.0

    rating: Optional[int] = None
    raw_rating = _safe_float(payload.get("user_rating") or payload.get("rating"))
    if raw_rating is not None and raw_rating > 0.0:
        scaled = raw_rating * 2.0 if raw_rating <= 5.0 else raw_rating
        rating = max(1, min(10, int(round(scaled))))

    player = _clean_text(payload.get("player")) or None
    device = _clean_text(payload.get("device") or payload.get("machine_id")) or player or None
    rating_key = normalize_plex_rating_key(payload.get("rating_key"))
    file_path = _clean_text(payload.get("file_path") or payload.get("file")) or None

    raw_poster = _clean_text(payload.get("poster_url") or payload.get("thumb_url")) or None
    poster_url = _safe_plex_artwork_url(raw_poster)
    if not poster_url:
        fallback_imdb = ids.get("imdb") or show_ids.get("imdb")
        if fallback_imdb:
            poster_url = f"https://images.metahub.space/poster/medium/{fallback_imdb}/img"
    raw_backdrop = _clean_text(payload.get("art_url") or payload.get("backdrop_url")) or None
    backdrop_url = _safe_plex_artwork_url(raw_backdrop)

    raw_payload: dict[str, Any] = {}
    gp_rating_key = normalize_plex_rating_key(payload.get("grandparent_rating_key"))
    if gp_rating_key:
        raw_payload["Metadata"] = {"grandparentRatingKey": gp_rating_key}

    return ParsedMedia(
        event=event,
        username=username,
        media_type=media_type,
        title=title or (show_title or "Unknown"),
        show_title=show_title,
        show_year=show_year,
        season=season,
        episode=episode,
        year=year,
        rating=rating,
        progress=progress,
        duration_ms=duration_ms,
        view_offset_ms=view_offset_ms,
        player=player,
        device=device,
        library_section_title=library_name or None,
        server_type="tautulli",
        rating_key=rating_key,
        file_path=file_path,
        poster_url=poster_url,
        backdrop_url=backdrop_url,
        ids=ids,
        show_ids=show_ids,
        ids_scope=ids_scope,
        raw_payload=raw_payload,
    )
