"""Normalize and compare tracker snapshots without performing provider I/O."""

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Optional, cast

from app.media_identity import (
    IdentityIndex,
    MatchIdentity,
    catalog_runtime_ms,
    episode_numbers,
    match_identity,
    movie_identity,
    positive_number,
)

Record = dict[str, Any]


def validate_tracker_media(media: Any, kind: str, label: str) -> None:
    if (
        not isinstance(media, dict)
        or ("ids" in media and not isinstance(media["ids"], dict))
        or not movie_identity(kind, media).usable
    ):
        raise RuntimeError(f"{label} contains an item without a usable media identity.")


def validate_tracker_seasons(seasons: Any, label: str) -> None:
    if not isinstance(seasons, list):
        raise RuntimeError(f"{label} contains invalid season data.")
    for season in seasons:
        if (
            not isinstance(season, dict)
            or positive_number(season.get("number"), minimum=0) is None
            or not isinstance(season.get("episodes"), list)
        ):
            raise RuntimeError(f"{label} contains invalid season data.")
        if any(
            not isinstance(episode, dict) or positive_number(episode.get("number")) is None
            for episode in season["episodes"]
        ):
            raise RuntimeError(f"{label} contains invalid episode data.")


def validate_account_rating(value: Any, label: str, minimum: float = 1) -> float:
    if type(value) not in (int, float) or not minimum <= value <= 10:
        raise RuntimeError(f"{label} contains an invalid rating.")
    return float(value)


@dataclass
class TrackerIndex:
    movies: IdentityIndex[Record] = field(default_factory=IdentityIndex)
    ratings: IdentityIndex[Record] = field(default_factory=IdentityIndex)
    episodes: IdentityIndex[Record] = field(default_factory=IdentityIndex)
    completed_shows: IdentityIndex[Record] = field(default_factory=IdentityIndex)


def _series_item(row: Record) -> Record:
    return row.get("show") or row.get("anime") or row


def _series_identity(row: Record, coordinates: tuple[int, int] | None = None) -> MatchIdentity:
    show = _series_item(row)
    kind = "episode" if coordinates is not None else "show"
    return match_identity(kind, show.get("ids"), show.get("title"), show.get("year"), coordinates)


def _episode_rows(shows: list[Record], *, simkl: bool) -> list[tuple[Record, tuple[int, int], Record]]:
    entries = []
    for show in shows:
        seasons = show.get("seasons") or []
        if not isinstance(seasons, list):
            continue
        for season in seasons:
            for episode in season.get("episodes", []):
                if simkl and not (episode.get("watched") or episode.get("completed") or episode.get("watched_at")):
                    continue
                coordinates = episode_numbers(season.get("number"), episode.get("number"))
                if coordinates is not None:
                    entries.append((show, coordinates, episode))
    return entries


def _movie_item(row: Record, *, simkl: bool) -> Record:
    return row.get("movie") or (row if simkl else {})


def _simkl_watched(movie: Record) -> bool:
    return movie.get("status", "completed") == "completed" or bool(movie.get("last_watched_at"))


def index_trakt(
    movies: list[Record], episodes: list[tuple[Record, tuple[int, int], Record]], ratings: list[Record]
) -> TrackerIndex:
    index = TrackerIndex()
    for row in movies:
        index.movies.add(movie_identity("movie", _movie_item(row, simkl=False)), row)
    for row in ratings:
        identity = movie_identity("movie", _movie_item(row, simkl=False))
        index.ratings.add(identity, {**row, "identity": identity})
    for show, coordinates, episode in episodes:
        index.episodes.add(_series_identity(show, coordinates), episode)
    return index


def index_simkl(
    movies: list[Record], shows: list[Record], episodes: list[tuple[Record, tuple[int, int], Record]]
) -> TrackerIndex:
    index = TrackerIndex()
    for row in movies:
        movie = _movie_item(row, simkl=True)
        identity = movie_identity("movie", movie)
        if _simkl_watched(row):
            index.movies.add(identity, row)
        rating = row.get("user_rating") or movie.get("user_rating")
        if rating:
            index.ratings.add(
                identity,
                {"rating": rating, "rated_at": row.get("rated_at") or movie.get("rated_at"), "identity": identity},
            )
    for row in shows:
        if row.get("status") == "completed" and not row.get("seasons"):
            index.completed_shows.add(_series_identity(row), row)
    for show, coordinates, episode in episodes:
        index.episodes.add(_series_identity(show, coordinates), episode)
    return index


def compare_trakt_simkl(
    trakt_movies: list[Record],
    trakt_shows: list[Record],
    trakt_movie_ratings: list[Record],
    simkl_movies: list[Record],
    simkl_shows: list[Record],
) -> list[Record]:
    trakt_episodes = _episode_rows(trakt_shows, simkl=False)
    simkl_episodes = _episode_rows(simkl_shows, simkl=True)
    trakt = index_trakt(trakt_movies, trakt_episodes, trakt_movie_ratings)
    simkl = index_simkl(simkl_movies, simkl_shows, simkl_episodes)
    return [
        *_compare_movies(trakt_movies, trakt, simkl, from_simkl=False),
        *_compare_episodes(trakt_episodes, trakt, simkl, from_simkl=False),
        *_compare_movies(simkl_movies, simkl, trakt, from_simkl=True),
        *_compare_episodes(simkl_episodes, simkl, trakt, from_simkl=True),
    ]


def _watch_fields(watched_at: object) -> Record:
    return {
        "sync_type": "watched",
        "source_status": "watched",
        "target_status": "unwatched",
        "source_rating": None,
        "target_rating": None,
        "watched_at": watched_at,
    }


def _compare_movies(
    rows: list[Record], source: TrackerIndex, target: TrackerIndex, *, from_simkl: bool
) -> list[Record]:
    diff = []
    direction, suffix = ("simkl_to_trakt", "s2t") if from_simkl else ("trakt_to_simkl", "t2s")
    for row in rows:
        if from_simkl and not _simkl_watched(row):
            continue
        movie = _movie_item(row, simkl=from_simkl)
        ids = movie.get("ids") or {}
        title = movie.get("title") or "Unknown Movie"
        identity = movie_identity("movie", movie)
        year = identity.year
        primary_id = ids.get("imdb") or ids.get("tmdb") or f"{title}_{year}"
        watched = target.movies.match(identity)
        if watched.ambiguous or source.movies.match(identity).ambiguous:
            continue
        media = {
            "media_type": "movie",
            "title": title,
            "year": year,
            "season": None,
            "episode": None,
            "show_title": None,
            "direction": direction,
            "ids": ids,
        }
        if watched.value is None:
            diff.append(
                {
                    **media,
                    **_watch_fields(row.get("last_watched_at")),
                    "duration_ms": catalog_runtime_ms(movie.get("runtime")),
                    "id": f"diff_movie_{suffix}_{primary_id}",
                }
            )

        own = source.ratings.match(identity)
        other = target.ratings.match(identity)
        if not own.value or other.ambiguous:
            continue
        rating = int(own.value.get("rating") or 0)
        target_rating = int(other.value.get("rating") or 0) if other.value else None
        if not rating or rating == target_rating:
            continue
        own_time = own.value.get("rated_at")
        other_time = other.value.get("rated_at") if other.value else None
        # A canonical movie identity keeps the forward and reverse rating rows paired.
        conflict_key = _rating_conflict_key(identity, other.value["identity"]) if other.value else None
        diff.append(
            {
                **media,
                "id": f"diff_movie_rating_{suffix}_{primary_id}",
                "sync_type": "rating",
                "source_status": f"{rating}/10",
                "target_status": f"{target_rating}/10" if target_rating else "unrated",
                "source_rating": rating,
                "target_rating": target_rating,
                "watched_at": None,
                "rating_conflict_key": conflict_key,
                "trakt_rated_at": other_time if from_simkl else own_time,
                "simkl_rated_at": own_time if from_simkl else other_time,
            }
        )
    return diff


def _rating_conflict_key(left: MatchIdentity, right: MatchIdentity) -> str:
    for provider, value in left.ids.items():
        if right.ids.get(provider) == value:
            return f"movie:{provider}:{value}"
    return f"movie:ty:{left.title}:{left.year}"


def _compare_episodes(
    rows: list[tuple[Record, tuple[int, int], Record]],
    source: TrackerIndex,
    target: TrackerIndex,
    *,
    from_simkl: bool,
) -> list[Record]:
    diff = []
    direction, suffix = ("simkl_to_trakt", "s2t") if from_simkl else ("trakt_to_simkl", "t2s")
    for row, coordinates, episode in rows:
        show = _series_item(row)
        identity = _series_identity(row, coordinates)
        result = target.episodes.match(identity)
        if result.value is not None or result.ambiguous or source.episodes.match(identity).ambiguous:
            continue
        completed = target.completed_shows.match(_series_identity(row))
        if completed.value is not None or completed.ambiguous:
            continue
        season, number = coordinates
        ids = show.get("ids") or {}
        title = show.get("title") or "Unknown Show"
        year = identity.year
        primary_id = ids.get("imdb") or ids.get("tvdb") or f"{title}_{year}"
        diff.append(
            {
                "id": f"diff_ep_{suffix}_{primary_id}_s{season}e{number}",
                "media_type": "episode",
                "title": f"S{season:02d}E{number:02d}",
                "year": year,
                "season": season,
                "episode": number,
                "show_title": title,
                "direction": direction,
                "ids": ids,
                **_watch_fields(episode.get("watched_at" if from_simkl else "last_watched_at")),
                "duration_ms": catalog_runtime_ms(episode.get("runtime")),
            }
        )
    return diff


def extract_simkl_items(resp: dict[str, Any], key: str) -> list[dict[str, Any]]:
    """Extract lists of media items from varied Simkl API responses."""
    if not isinstance(resp, dict):
        raise RuntimeError("Simkl library snapshot is not an object.")
    if resp.get("error") or resp.get("code"):
        raise RuntimeError("Simkl library snapshot contains an API error.")
    items = resp.get(key)
    if isinstance(items, list):
        return _validate_simkl_items(items, key)
    if key in resp:
        raise RuntimeError("Simkl library snapshot contains an invalid item collection.")
    # In some endpoints, Simkl groups by status: 'completed', 'watching', etc.
    combined: list[dict[str, Any]] = []
    groups_found = False
    for status_group in ("completed", "watching", "hold", "dropped", "plantowatch", "plan_to_watch"):
        if status_group in resp:
            groups_found = True
            if not isinstance(resp[status_group], list):
                raise RuntimeError("Simkl library snapshot contains an invalid status collection.")
            for item in resp[status_group]:
                if not isinstance(item, dict):
                    raise RuntimeError("Simkl library snapshot contains malformed items.")
                item_copy = dict(item)
                item_copy.setdefault("status", status_group)
                combined.append(item_copy)
    if not groups_found:
        raise RuntimeError("Simkl library snapshot did not contain a recognized collection.")
    return _validate_simkl_items(combined, key)


def _validate_simkl_items(items: list[Any], key: str) -> list[Record]:
    label = "Simkl library snapshot"
    for item in items:
        if not isinstance(item, dict):
            raise RuntimeError(f"{label} contains malformed items.")
        if key == "movies":
            validate_tracker_media(_movie_item(item, simkl=True), "movie", label)
            if item.get("user_rating") not in (None, 0):
                validate_account_rating(item["user_rating"], label)
        else:
            validate_tracker_media(_series_item(item), "show", label)
            if item.get("seasons") is not None:
                validate_tracker_seasons(item["seasons"], label)
    return cast(list[Record], items)


def compare_trakt_tmdb(
    trakt_ratings: list[Record], tmdb_movies: list[Record], tmdb_shows: list[Record]
) -> list[Record]:
    tmdb_counts: Counter[tuple[str, str]] = Counter()
    trakt_counts = Counter(
        ("movie" if row.get("movie") else "show", str(media.get("ids", {}).get("tmdb") or "").strip())
        for row in trakt_ratings
        if (media := row.get("movie") or row.get("show"))
    )
    tmdb_ratings: dict[tuple[str, str], float] = {}
    tmdb_items: dict[tuple[str, str], dict[str, Any]] = {}
    for media_type, entries in (("movie", tmdb_movies), ("show", tmdb_shows)):
        for entry in entries:
            numeric_id = positive_number(entry.get("id"))
            if numeric_id is None:
                raise RuntimeError("TMDb ratings snapshot contains an invalid media ID.")
            key = (media_type, str(numeric_id))
            tmdb_counts[key] += 1
            tmdb_ratings[key] = validate_account_rating(entry.get("rating"), "TMDb ratings snapshot", minimum=0.5)
            tmdb_items[key] = entry

    discrepancies: list[dict[str, Any]] = []
    trakt_keys: set[tuple[str, str]] = set()
    for entry in trakt_ratings:
        media = entry.get("movie") or entry.get("show") or {}
        ids = media.get("ids") or {}
        tmdb_id = str(ids.get("tmdb") or "").strip()
        rating = entry.get("rating")
        media_type = "movie" if entry.get("movie") else "show" if entry.get("show") else ""
        if not tmdb_id or media_type not in {"movie", "show"} or rating is None:
            continue
        key = (media_type, tmdb_id)
        trakt_keys.add(key)
        if trakt_counts[key] != 1 or tmdb_counts[key] > 1:
            continue
        source_rating = float(rating)
        target_rating = tmdb_ratings.get(key)
        if target_rating is not None and trakt_rating(target_rating) == trakt_rating(source_rating):
            continue
        title = str(media.get("title") or "Unknown title")
        year = media.get("year")
        display = tmdb_items.get((media_type, tmdb_id), {})
        conflict_key = f"{media_type}:tmdb:{tmdb_id}" if target_rating is not None else None
        common = {
            "media_type": media_type,
            "title": title,
            "year": year,
            "sync_type": "rating",
            "ids": {**ids, "tmdb": tmdb_id},
            "match_confidence": "exact_tmdb_id",
            "match_reason": "Matched by shared TMDb ID",
            "tmdb_title": display.get("title") or display.get("name"),
            "rating_conflict_key": conflict_key,
            "trakt_rated_at": entry.get("rated_at"),
            "tmdb_rated_at": display.get("rated_at") or display.get("created_at"),
        }
        discrepancies.append(
            {
                **common,
                "id": f"diff_rating_trakt_to_tmdb_{media_type}_{tmdb_id}",
                "direction": "trakt_to_tmdb",
                "source_status": f"{source_rating:g}/10",
                "target_status": f"{target_rating:g}/10" if target_rating is not None else "unrated",
                "source_rating": source_rating,
                "target_rating": target_rating,
                "source_of_truth": "trakt",
            }
        )
        if target_rating is not None:
            discrepancies.append(
                {
                    **common,
                    "id": f"diff_rating_tmdb_to_trakt_{media_type}_{tmdb_id}",
                    "direction": "tmdb_to_trakt",
                    "source_status": f"{target_rating:g}/10",
                    "target_status": f"{source_rating:g}/10",
                    "source_rating": target_rating,
                    "target_rating": source_rating,
                    "source_of_truth": "tmdb",
                }
            )

    for (media_type, tmdb_id), source_rating in tmdb_ratings.items():
        if (media_type, tmdb_id) in trakt_keys or tmdb_counts[media_type, tmdb_id] != 1:
            continue
        display = tmdb_items[(media_type, tmdb_id)]
        title = str(display.get("title") or display.get("name") or "Unknown title")
        discrepancies.append(
            {
                "id": f"diff_rating_tmdb_to_trakt_{media_type}_{tmdb_id}",
                "media_type": media_type,
                "title": title,
                "year": None,
                "direction": "tmdb_to_trakt",
                "sync_type": "rating",
                "source_status": f"{source_rating:g}/10",
                "target_status": "unrated",
                "source_rating": source_rating,
                "target_rating": None,
                "ids": {"tmdb": tmdb_id},
                "match_confidence": "exact_tmdb_id",
                "match_reason": "Matched by shared TMDb ID",
                "source_of_truth": "tmdb",
                "tmdb_title": title,
                "tmdb_rated_at": display.get("rated_at") or display.get("created_at"),
            }
        )
    return discrepancies


def conflict_group(item: Record) -> tuple[str, str] | None:
    key = item.get("rating_conflict_key")
    if not key or item.get("sync_type") != "rating":
        return None
    direction = item.get("direction")
    peer = "tmdb" if direction in {"trakt_to_tmdb", "tmdb_to_trakt"} else "simkl"
    return str(key), peer


def rating_timestamp(value: Any) -> Optional[datetime]:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed
    except (TypeError, ValueError):
        return None


def resolve_rating_conflicts(
    all_items: list[Record],
    candidates: list[dict[str, Any]],
    policy: str,
    *,
    allow_manual_skip: bool,
) -> tuple[list[dict[str, Any]], int, Optional[str]]:
    if policy not in {"manual", "trakt", "simkl", "tmdb", "newest"}:
        return candidates, 0, "Unknown rating conflict policy."

    grouped: dict[tuple[str, str], list[Record]] = {}
    for item in candidates:
        namespace = conflict_group(item)
        if namespace is not None:
            grouped.setdefault(namespace, []).append(item)

    excluded_ids: set[str] = set()
    resolved: list[dict[str, Any]] = []
    skipped_groups = 0
    for (key, other_tracker), group in grouped.items():
        directions = {str(item.get("direction")) for item in group}
        if policy == "manual":
            if len(directions) < 2:
                continue
            if allow_manual_skip:
                excluded_ids.update(str(item["id"]) for item in group)
                skipped_groups += 1
                continue
            return (
                candidates,
                0,
                "Both directions of a rating conflict were selected. Choose one row or select a conflict policy.",
            )

        if policy == "newest":
            detail = group[0]
            trakt_time = rating_timestamp(detail.get("trakt_rated_at"))
            other_time = rating_timestamp(detail.get(f"{other_tracker}_rated_at"))
            if trakt_time is None or other_time is None:
                return (
                    candidates,
                    0,
                    "Newest rating policy needs rated_at timestamps from both trackers for every selected conflict.",
                )
            if trakt_time == other_time:
                return (
                    candidates,
                    0,
                    f"A rating conflict has equal timestamps; choose Trakt, {other_tracker.title()}, "
                    "or manual selection.",
                )
            source = "trakt" if trakt_time > other_time else other_tracker
        else:
            source = policy

        chosen_direction = f"{source}_to_{other_tracker}" if source == "trakt" else f"{source}_to_trakt"
        full_group = [item for item in all_items if conflict_group(item) == (key, other_tracker)]
        chosen = next((item for item in full_group if item.get("direction") == chosen_direction), None)
        if chosen is None:
            return (
                candidates,
                0,
                f"Could not find the {source}-sourced action for rating conflict {key}. Rescan and try again.",
            )
        resolved.append(chosen)

    passthrough = [item for item in candidates if not item.get("rating_conflict_key")]
    if policy == "manual":
        passthrough.extend(
            item for item in candidates if item.get("rating_conflict_key") and str(item.get("id")) not in excluded_ids
        )
    else:
        passthrough.extend(resolved)
    deduped = {str(item["id"]): item for item in passthrough}
    return list(deduped.values()), skipped_groups, None


def build_simkl_history_payload(items: list[dict[str, Any]]) -> dict[str, Any]:
    """Convert discrepancy items into a Simkl /sync/history payload."""
    movies: list[dict[str, Any]] = []
    shows: list[dict[str, Any]] = []

    # Group show episodes by show title and IDs
    shows_map: dict[tuple[object, ...], dict[str, Any]] = {}

    for item in items:
        if item["media_type"] == "movie":
            m: dict[str, Any] = {
                "title": item["title"],
                "ids": item.get("ids", {}),
            }
            if item.get("year"):
                m["year"] = item["year"]
            if item.get("watched_at"):
                m["watched_at"] = item["watched_at"]
            movies.append(m)
        else:
            s_title = item.get("show_title") or item["title"]
            identity = match_identity("show", item.get("ids"), s_title, item.get("year"))
            key = (tuple(identity.ids.items()), identity.title, identity.year)
            if key not in shows_map:
                s_data: dict[str, Any] = {
                    "title": s_title,
                    "ids": item.get("ids", {}),
                    "seasons": [],
                }
                if item.get("year"):
                    s_data["year"] = item["year"]
                shows_map[key] = s_data

            s_entry = shows_map[key]
            s_num = item.get("season", 1)
            ep_num = item.get("episode", 1)

            season_entry = next((s for s in s_entry["seasons"] if s["number"] == s_num), None)
            if not season_entry:
                season_entry = {"number": s_num, "episodes": []}
                s_entry["seasons"].append(season_entry)

            ep_data: dict[str, Any] = {"number": ep_num}
            if item.get("watched_at"):
                ep_data["watched_at"] = item["watched_at"]
            season_entry["episodes"].append(ep_data)

    shows.extend(shows_map.values())
    payload: dict[str, Any] = {}
    if movies:
        payload["movies"] = movies
    if shows:
        payload["shows"] = shows
    return payload


def build_simkl_ratings_payload(items: list[dict[str, Any]]) -> dict[str, Any]:
    """Convert discrepancy items into a Simkl /sync/ratings payload."""
    movies: list[dict[str, Any]] = []
    shows: list[dict[str, Any]] = []

    for item in items:
        rating = item.get("source_rating") or 10
        if item["media_type"] == "movie":
            m: dict[str, Any] = {
                "title": item["title"],
                "rating": rating,
                "ids": item.get("ids", {}),
            }
            if item.get("year"):
                m["year"] = item["year"]
            movies.append(m)
        else:
            s_title = item.get("show_title") or item["title"]
            s: dict[str, Any] = {
                "title": s_title,
                "rating": rating,
                "ids": item.get("ids", {}),
            }
            if item.get("year"):
                s["year"] = item["year"]
            shows.append(s)

    payload: dict[str, Any] = {}
    if movies:
        payload["movies"] = movies
    if shows:
        payload["shows"] = shows
    return payload


def build_trakt_history_payload(items: list[dict[str, Any]]) -> dict[str, Any]:
    """Convert discrepancy items into a Trakt /sync/history payload."""
    movies: list[dict[str, Any]] = []
    shows_map: dict[tuple[object, ...], dict[str, Any]] = {}

    for item in items:
        if item["media_type"] == "movie":
            m: dict[str, Any] = {
                "title": item["title"],
                "ids": item.get("ids", {}),
            }
            if item.get("year"):
                m["year"] = item["year"]
            if item.get("watched_at"):
                m["watched_at"] = item["watched_at"]
            movies.append(m)
        else:
            s_title = item.get("show_title") or item["title"]
            identity = match_identity("show", item.get("ids"), s_title, item.get("year"))
            key = (tuple(identity.ids.items()), identity.title, identity.year)
            if key not in shows_map:
                s_data: dict[str, Any] = {
                    "title": s_title,
                    "ids": item.get("ids", {}),
                    "seasons": [],
                }
                if item.get("year"):
                    s_data["year"] = item["year"]
                shows_map[key] = s_data

            s_entry = shows_map[key]
            s_num = item.get("season", 1)
            ep_num = item.get("episode", 1)

            season_entry = next((s for s in s_entry["seasons"] if s["number"] == s_num), None)
            if not season_entry:
                season_entry = {"number": s_num, "episodes": []}
                s_entry["seasons"].append(season_entry)

            ep_data: dict[str, Any] = {"number": ep_num}
            if item.get("watched_at"):
                ep_data["watched_at"] = item["watched_at"]
            season_entry["episodes"].append(ep_data)

    payload: dict[str, Any] = {}
    if movies:
        payload["movies"] = movies
    if shows_map:
        payload["shows"] = list(shows_map.values())
    return payload


def trakt_rating(value: Any) -> int:
    """Round half upward and clamp to Trakt's integer scale of 1–10."""
    return max(1, min(10, int(Decimal(str(value)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))))


def build_trakt_ratings_payload(items: list[dict[str, Any]]) -> dict[str, Any]:
    """Convert discrepancy items into a Trakt /sync/ratings payload."""
    movies: list[dict[str, Any]] = []
    shows: list[dict[str, Any]] = []

    for item in items:
        rating = trakt_rating(item.get("source_rating") or 10)
        if item["media_type"] == "movie":
            m: dict[str, Any] = {
                "title": item["title"],
                "rating": rating,
                "ids": item.get("ids", {}),
            }
            if item.get("year"):
                m["year"] = item["year"]
            movies.append(m)
        else:
            s_title = item.get("show_title") or item["title"]
            s: dict[str, Any] = {
                "title": s_title,
                "rating": rating,
                "ids": item.get("ids", {}),
            }
            if item.get("year"):
                s["year"] = item["year"]
            shows.append(s)

    payload: dict[str, Any] = {}
    if movies:
        payload["movies"] = movies
    if shows:
        payload["shows"] = shows
    return payload


# -------------------------------------------------------------------------
# Helper Utilities
# -------------------------------------------------------------------------
