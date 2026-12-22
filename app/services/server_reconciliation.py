"""Compare normalized media-server records with Trakt watched state and ratings."""

import math
from dataclasses import dataclass, field
from typing import Any

from app.media_identity import (
    IdentityIndex,
    MatchIdentity,
    catalog_runtime_ms,
    episode_numbers,
    mapping,
    match_identity,
    provider_identifier,
)

Record = dict[str, Any]

SUPPORTED_MEDIA_SERVERS: tuple[str, ...] = ("plex", "jellyfin", "emby")
CANONICAL_PROVIDERS: tuple[str, ...] = ("imdb", "tmdb", "tvdb")


def normalize_server_pair(source_server: str | None, target_server: str | None) -> tuple[str, str]:
    """Validate and normalize a distinct pair of supported media servers."""
    source = (source_server or "").strip().lower()
    target = (target_server or "").strip().lower()
    if source not in SUPPORTED_MEDIA_SERVERS:
        raise ValueError(f"Unsupported source server: '{source_server or ''}'. Must be one of plex, jellyfin, emby.")
    if target not in SUPPORTED_MEDIA_SERVERS:
        raise ValueError(f"Unsupported target server: '{target_server or ''}'. Must be one of plex, jellyfin, emby.")
    if source == target:
        raise ValueError("Source and target media servers must be different.")
    return source, target


def _canonical_ids(raw: object) -> dict[str, str]:
    raw_map = {str(key).strip().lower(): value for key, value in mapping(raw).items()}
    return {
        provider: normalized
        for provider in CANONICAL_PROVIDERS
        if (normalized := provider_identifier(provider, raw_map.get(provider))) is not None
    }


@dataclass(frozen=True)
class CanonicalMediaKey:
    """Strict external-GUID comparison key with explicit namespace separation."""

    kind: str
    item_ids: dict[str, str]
    series_ids: dict[str, str]
    coordinates: tuple[int, int] | None = None

    @property
    def usable(self) -> bool:
        if self.kind == "movie":
            return bool(self.item_ids)
        return self.coordinates is not None and bool(self.series_ids or self.item_ids)

    def keys(self) -> list[tuple[object, ...]]:
        if self.kind == "movie":
            return [("movie", None, "item", provider, value) for provider, value in self.item_ids.items()]
        series_keys: list[tuple[object, ...]] = [
            ("episode", self.coordinates, "series", provider, value) for provider, value in self.series_ids.items()
        ]
        item_keys: list[tuple[object, ...]] = [
            ("episode", self.coordinates, "item", provider, value) for provider, value in self.item_ids.items()
        ]
        return series_keys + item_keys

    def conflicts_with(self, other: "CanonicalMediaKey") -> bool:
        item_conflict = any(
            value != other.item_ids[provider] for provider, value in self.item_ids.items() if provider in other.item_ids
        )
        series_conflict = any(
            value != other.series_ids[provider]
            for provider, value in self.series_ids.items()
            if provider in other.series_ids
        )
        return item_conflict or series_conflict

    def shared_providers(self, other: "CanonicalMediaKey") -> list[str]:
        shared: set[str] = set()
        for provider, value in self.item_ids.items():
            if other.item_ids.get(provider) == value:
                shared.add(provider)
        for provider, value in self.series_ids.items():
            if other.series_ids.get(provider) == value:
                shared.add(provider)
        return sorted(shared)


def canonical_row_key(kind: str, row: Record) -> CanonicalMediaKey:
    """Build a strict canonical key for a movie or episode row without title fallback."""
    if kind == "movie":
        return CanonicalMediaKey("movie", _canonical_ids(row.get("ids")), {}, None)
    coords = episode_numbers(row.get("season"), row.get("episode"))
    return CanonicalMediaKey("episode", _canonical_ids(row.get("ids")), _canonical_ids(row.get("series_ids")), coords)


class StrictCanonicalIndex:
    """Matches rows strictly by canonical external GUIDs; skips absent or ambiguous copies."""

    def __init__(self) -> None:
        self._records: list[tuple[CanonicalMediaKey, Record]] = []
        self._keys: dict[tuple[object, ...], set[int]] = {}

    def add(self, key: CanonicalMediaKey, row: Record) -> None:
        if not key.usable:
            return
        index = len(self._records)
        self._records.append((key, row))
        for lookup_key in key.keys():
            self._keys.setdefault(lookup_key, set()).add(index)

    def match(self, key: CanonicalMediaKey) -> tuple[CanonicalMediaKey | None, Record | None, bool]:
        if not key.usable:
            return None, None, True
        possible: set[int] = set()
        for lookup_key in key.keys():
            possible.update(self._keys.get(lookup_key, ()))
        if not possible:
            return None, None, False
        if len(possible) > 1:
            return None, None, True
        cand_key, cand_row = self._records[possible.pop()]
        if key.conflicts_with(cand_key):
            return None, None, True
        return cand_key, cand_row, False


def movie_identity(item: Record) -> MatchIdentity:
    return match_identity("movie", item.get("ids"), item.get("title"), item.get("year"), providers=("imdb", "tmdb"))


def episode_identity(show: Record, season: object, episode: object, *, ratings: bool = False) -> MatchIdentity:
    providers = ("imdb", "tvdb") if ratings else ("imdb", "tmdb", "tvdb")
    return match_identity(
        "episode",
        show.get("ids"),
        show.get("title"),
        show.get("year"),
        episode_numbers(season, episode),
        providers=providers,
    )


@dataclass
class TraktLibrary:
    """Indices keep history and rating matches separate."""

    movies: IdentityIndex[Record] = field(default_factory=IdentityIndex)
    episodes: IdentityIndex[Record] = field(default_factory=IdentityIndex)
    movie_ratings: IdentityIndex[int] = field(default_factory=IdentityIndex)
    episode_ratings: IdentityIndex[int] = field(default_factory=IdentityIndex)

    def add_history(self, movies: list[Record], shows: list[Record]) -> None:
        for row in movies:
            self.movies.add(movie_identity(row.get("movie") or {}), row)
        for row in shows:
            show = row.get("show") or {}
            for season in row.get("seasons", []):
                for episode in season.get("episodes", []):
                    self.episodes.add(episode_identity(show, season.get("number"), episode.get("number")), episode)

    def add_movie_ratings(self, rows: list[Record]) -> None:
        for row in rows:
            self.movie_ratings.add(movie_identity(row.get("movie") or {}), int(row.get("rating", 0)))

    def add_episode_ratings(self, rows: list[Record]) -> None:
        for row in rows:
            show = row.get("show") or {}
            episode = row.get("episode") or {}
            self.episode_ratings.add(
                episode_identity(show, episode.get("season"), episode.get("number"), ratings=True),
                int(row.get("rating", 0)),
            )

    def compare(self, server_name: str, kind: str, rows: list[Record], *, ratings: bool) -> list[Record]:
        differences = []
        for row in rows:
            if kind == "movie":
                server_title = row["title"]
                series = season = episode = None
                key = movie_identity(row)
                watched = self.movies.match(key)
                rating = self.movie_ratings.match(key)
            else:
                server_title = row.get("title", "")
                series = row.get("series_title", "")
                coordinates = episode_numbers(row.get("season"), row.get("episode"))
                if coordinates is None:
                    continue
                season, episode = coordinates
                show = {"ids": row.get("series_ids"), "title": series, "year": row.get("series_year")}
                key = episode_identity(show, season, episode)
                watched = self.episodes.match(key)
                rating = self.episode_ratings.match(episode_identity(show, season, episode, ratings=True))
            if watched.ambiguous:
                continue
            played = watched.value is not None and int(watched.value.get("plays", 0)) > 0
            discrepancy = classify(
                server_name,
                kind,
                row,
                server_title,
                series,
                season,
                episode,
                played,
                rating.value,
                ratings,
                trakt_watched_at=watched.value.get("last_watched_at") if watched.value else None,
            )
            if discrepancy is not None:
                if discrepancy["status"] == "trakt_only" and watched.value is not None:
                    source = (watched.value.get("movie") or {}) if kind == "movie" else watched.value
                    discrepancy["duration_ms"] = catalog_runtime_ms(source.get("runtime"))
                differences.append(discrepancy)
        return differences


def classify(
    server: str,
    kind: str,
    row: Record,
    title: str,
    series: str | None,
    season: int | None,
    episode: int | None,
    trakt_watched: bool,
    trakt_rating: int | None,
    ratings_enabled: bool,
    *,
    trakt_watched_at: object | None = None,
) -> Record | None:
    server_watched = row.get("is_watched", False)
    server_rating = row.get("user_rating")
    if trakt_watched and not server_watched:
        status, action = "trakt_only", f"mark_{server}_watched"
    elif server_watched and not trakt_watched:
        status, action = f"{server}_only", "sync_to_trakt"
    elif (
        ratings_enabled and trakt_rating is not None and (server_rating is None or round(server_rating) != trakt_rating)
    ):
        status, action = "rating_mismatch", f"sync_rating_to_{server}"
    else:
        return None

    rating_key = row["rating_key"]
    return {
        "id": f"{server}:{kind}:{rating_key}",
        "server": server,
        "type": kind,
        "title": title,
        "series_title": series,
        "season": season,
        "episode": episode,
        "year": row.get("year"),
        "rating_key": rating_key,
        "ids": row.get("ids") or {},
        "status": status,
        "server_watched": server_watched,
        "plex_watched": server_watched,
        "trakt_watched": trakt_watched,
        "server_rating": server_rating,
        "plex_rating": server_rating,
        "trakt_rating": trakt_rating,
        "action_recommended": action,
        "watched_at": trakt_watched_at if status == "trakt_only" else row.get("last_viewed_at"),
        **{
            key: row[key]
            for key in ("series_ids", "series_year", "library_section_title", "duration_ms", "file_path")
            if row.get(key) is not None
        },
    }


def trakt_history_payload(item: Record) -> Record:
    if item["type"] == "movie":
        return {"movies": [{"title": item["title"], "year": item.get("year"), "ids": item.get("ids")}]}
    if item.get("ids"):
        return {"episodes": [{"ids": item["ids"]}]}
    return {
        "shows": [
            {
                "title": item.get("series_title") or item["title"],
                "seasons": [{"number": item.get("season", 1), "episodes": [{"number": item.get("episode", 1)}]}],
            }
        ],
    }


def trakt_rating_payload(item: Record, rating: float) -> Record:
    if item["type"] == "movie":
        return {
            "movies": [
                {
                    "title": item["title"],
                    "year": item.get("year"),
                    "rating": round(rating),
                    "ids": item.get("ids"),
                }
            ],
        }
    return {"episodes": [{"rating": round(rating), "ids": item.get("ids")}]}


@dataclass
class SimklLibrary:
    """Indices for Simkl watched history and user ratings, keeping movies and episodes separate."""

    movies: IdentityIndex[Record] = field(default_factory=IdentityIndex)
    episodes: IdentityIndex[Record] = field(default_factory=IdentityIndex)
    movie_ratings: IdentityIndex[int] = field(default_factory=IdentityIndex)
    episode_ratings: IdentityIndex[int] = field(default_factory=IdentityIndex)

    def add_history(self, movies: list[Record], shows: list[Record]) -> None:
        for row in movies:
            movie = row.get("movie") or row
            identity = movie_identity(movie)
            status = str(row.get("status") or movie.get("status") or "completed").lower()
            if status == "completed" or row.get("last_watched_at") or movie.get("last_watched_at"):
                self.movies.add(identity, row)
            rating = row.get("user_rating") if row.get("user_rating") is not None else movie.get("user_rating")
            parsed_rating = _parse_rating(rating)
            if parsed_rating is not None and 1 <= round(parsed_rating) <= 10:
                self.movie_ratings.add(identity, round(parsed_rating))
        for row in shows:
            show = row.get("show") or row.get("anime") or row
            for season in row.get("seasons", []):
                if not isinstance(season, dict):
                    continue
                for episode in season.get("episodes", []):
                    if not isinstance(episode, dict):
                        continue
                    if not (episode.get("watched") or episode.get("completed") or episode.get("watched_at")):
                        continue
                    ep_key = episode_identity(show, season.get("number"), episode.get("number"))
                    self.episodes.add(ep_key, episode)
                    ep_rating = _parse_rating(episode.get("user_rating"))
                    if ep_rating is not None and 1 <= round(ep_rating) <= 10:
                        self.episode_ratings.add(
                            episode_identity(show, season.get("number"), episode.get("number"), ratings=True),
                            round(ep_rating),
                        )

    def compare(self, server_name: str, kind: str, rows: list[Record], *, ratings: bool) -> list[Record]:
        differences: list[Record] = []
        for row in rows:
            if kind == "movie":
                server_title = row["title"]
                series = season = episode = None
                key = movie_identity(row)
                watched = self.movies.match(key)
                rating = self.movie_ratings.match(key)
            else:
                server_title = row.get("title", "")
                series = row.get("series_title", "")
                coordinates = episode_numbers(row.get("season"), row.get("episode"))
                if coordinates is None:
                    continue
                season, episode = coordinates
                show = {"ids": row.get("series_ids"), "title": series, "year": row.get("series_year")}
                key = episode_identity(show, season, episode)
                watched = self.episodes.match(key)
                rating = self.episode_ratings.match(episode_identity(show, season, episode, ratings=True))
            if watched.ambiguous:
                continue
            played = watched.value is not None
            watched_at = None
            if watched.value is not None:
                watched_at = watched.value.get("last_watched_at") or watched.value.get("watched_at")
            discrepancy = classify_simkl(
                server_name,
                kind,
                row,
                server_title,
                series,
                season,
                episode,
                played,
                rating.value,
                ratings,
                simkl_watched_at=watched_at,
            )
            if discrepancy is not None:
                if discrepancy["status"] == "simkl_only" and watched.value is not None:
                    source = (watched.value.get("movie") or {}) if kind == "movie" else watched.value
                    runtime_ms = catalog_runtime_ms(source.get("runtime"))
                    if runtime_ms is not None:
                        discrepancy["duration_ms"] = runtime_ms
                differences.append(discrepancy)
        return differences


def classify_simkl(
    server: str,
    kind: str,
    row: Record,
    title: str,
    series: str | None,
    season: int | None,
    episode: int | None,
    simkl_watched: bool,
    simkl_rating: int | None,
    ratings_enabled: bool,
    *,
    simkl_watched_at: object | None = None,
) -> Record | None:
    server_watched = row.get("is_watched", False)
    server_rating = row.get("user_rating")
    if simkl_watched and not server_watched:
        status, action = "simkl_only", f"mark_{server}_watched"
    elif server_watched and not simkl_watched:
        status, action = f"{server}_only", "sync_to_simkl"
    elif (
        ratings_enabled and simkl_rating is not None and (server_rating is None or round(server_rating) != simkl_rating)
    ):
        status, action = "rating_mismatch", f"sync_rating_to_{server}"
    else:
        return None

    rating_key = row["rating_key"]
    return {
        "id": f"simkl:{server}:{kind}:{rating_key}",
        "mode": "server_to_simkl",
        "tracker": "simkl",
        "server": server,
        "type": kind,
        "title": title,
        "series_title": series,
        "season": season,
        "episode": episode,
        "year": row.get("year"),
        "rating_key": rating_key,
        "ids": row.get("ids") or {},
        "status": status,
        "server_watched": server_watched,
        "plex_watched": server_watched,
        "simkl_watched": simkl_watched,
        "trakt_watched": False,
        "server_rating": server_rating,
        "plex_rating": server_rating,
        "simkl_rating": simkl_rating,
        "trakt_rating": None,
        "action_recommended": action,
        "watched_at": simkl_watched_at if status == "simkl_only" else row.get("last_viewed_at"),
        **{
            key: row[key]
            for key in ("series_ids", "series_year", "library_section_title", "duration_ms", "file_path")
            if row.get(key) is not None
        },
    }


def simkl_history_payload(item: Record) -> Record:
    if item["type"] == "movie":
        entry: Record = {"title": item["title"], "year": item.get("year")}
        if item.get("ids"):
            entry["ids"] = dict(item["ids"])
        return {"movies": [entry]}
    show_entry: Record = {
        "title": item.get("series_title") or item["title"],
        "seasons": [{"number": item.get("season", 1), "episodes": [{"number": item.get("episode", 1)}]}],
    }
    if item.get("series_year") is not None:
        show_entry["year"] = item["series_year"]
    if item.get("series_ids"):
        show_entry["ids"] = dict(item["series_ids"])
    return {"shows": [show_entry]}


def simkl_rating_payload(item: Record, rating: float) -> Record:
    score = max(1, min(10, round(rating)))
    if item["type"] == "movie":
        entry: Record = {"title": item["title"], "year": item.get("year"), "rating": score}
        if item.get("ids"):
            entry["ids"] = dict(item["ids"])
        return {"movies": [entry]}
    show_entry: Record = {
        "title": item.get("series_title") or item["title"],
        "seasons": [
            {"number": item.get("season", 1), "episodes": [{"number": item.get("episode", 1), "rating": score}]}
        ],
    }
    if item.get("series_year") is not None:
        show_entry["year"] = item["series_year"]
    if item.get("series_ids"):
        show_entry["ids"] = dict(item["series_ids"])
    return {"shows": [show_entry]}


def _parse_rating(value: object) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        parsed = float(value)
    elif isinstance(value, str):
        token = value.strip()
        if not token:
            return None
        try:
            parsed = float(token)
        except ValueError:
            return None
    else:
        return None
    return parsed if math.isfinite(parsed) else None


def compare_media_servers(
    source_server: str,
    target_server: str,
    source_movies: list[Record],
    target_movies: list[Record],
    source_episodes: list[Record],
    target_episodes: list[Record],
    *,
    ratings: bool,
) -> list[Record]:
    """Compare two media servers strictly by canonical external GUIDs without clearing watched state."""
    source, target = normalize_server_pair(source_server, target_server)
    discrepancies: list[Record] = []

    for kind, src_rows, tgt_rows in (
        ("movie", source_movies, target_movies),
        ("episode", source_episodes, target_episodes),
    ):
        tgt_index = StrictCanonicalIndex()
        for tgt_row in tgt_rows:
            tgt_index.add(canonical_row_key(kind, tgt_row), tgt_row)

        matched_by_target_key: dict[str, list[tuple[CanonicalMediaKey, Record, CanonicalMediaKey, Record]]] = {}
        for src_row in src_rows:
            src_key = canonical_row_key(kind, src_row)
            tgt_key, matched_row, ambiguous = tgt_index.match(src_key)
            if ambiguous or tgt_key is None or matched_row is None:
                continue
            target_rk = str(matched_row.get("rating_key") or "")
            if not target_rk:
                continue
            matched_by_target_key.setdefault(target_rk, []).append((src_key, src_row, tgt_key, matched_row))

        for target_rk, pairs in matched_by_target_key.items():
            if len(pairs) != 1:
                continue
            src_key, src_row, tgt_key, tgt_row = pairs[0]
            src_watched = bool(src_row.get("is_watched", False))
            tgt_watched = bool(tgt_row.get("is_watched", False))
            src_rating = _parse_rating(src_row.get("user_rating"))
            tgt_rating = _parse_rating(tgt_row.get("user_rating"))

            rating_to_apply: float | None = None
            if src_watched and not tgt_watched:
                status = "source_only"
                flow_direction = "source_to_target"
                origin, dest = source, target
                origin_row, dest_row = src_row, tgt_row
                action = f"mark_{target}_watched"
            elif tgt_watched and not src_watched:
                status = "target_only"
                flow_direction = "target_to_source"
                origin, dest = target, source
                origin_row, dest_row = tgt_row, src_row
                action = f"mark_{source}_watched"
            elif (
                ratings
                and src_rating is not None
                and (tgt_rating is None or round(float(src_rating)) != round(float(tgt_rating)))
            ):
                status = "rating_mismatch"
                flow_direction = "source_to_target"
                origin, dest = source, target
                origin_row, dest_row = src_row, tgt_row
                action = f"sync_rating_to_{target}"
                rating_to_apply = float(src_rating)
            elif ratings and tgt_rating is not None and src_rating is None:
                status = "rating_mismatch"
                flow_direction = "target_to_source"
                origin, dest = target, source
                origin_row, dest_row = tgt_row, src_row
                action = f"sync_rating_to_{source}"
                rating_to_apply = float(tgt_rating)
            else:
                continue

            dest_rating_key = str(dest_row.get("rating_key") or "")
            origin_rating_key = str(origin_row.get("rating_key") or "")
            if not dest_rating_key:
                continue

            merged_ids = {**tgt_key.item_ids, **src_key.item_ids}
            merged_series_ids = {**tgt_key.series_ids, **src_key.series_ids}
            record: Record = {
                "id": f"s2s:{source}:{target}:{kind}:{origin}:{dest_rating_key}",
                "mode": "server_to_server",
                "server": dest,
                "source_server": source,
                "target_server": target,
                "origin_server": origin,
                "destination_server": dest,
                "direction": flow_direction,
                "type": kind,
                "title": origin_row.get("title") or dest_row.get("title") or "",
                "series_title": (origin_row.get("series_title") or dest_row.get("series_title"))
                if kind == "episode"
                else None,
                "season": src_key.coordinates[0] if src_key.coordinates else None,
                "episode": src_key.coordinates[1] if src_key.coordinates else None,
                "year": origin_row.get("year") or dest_row.get("year"),
                "rating_key": dest_rating_key,
                "origin_rating_key": origin_rating_key,
                "source_rating_key": str(src_row.get("rating_key") or ""),
                "target_rating_key": target_rk,
                "ids": merged_ids,
                "status": status,
                "source_watched": src_watched,
                "target_watched": tgt_watched,
                "source_rating": src_rating,
                "target_rating": tgt_rating,
                "rating_to_apply": rating_to_apply,
                "action_recommended": action,
                "watched_at": origin_row.get("last_viewed_at"),
                "match_confidence": "high",
                "matched_by": src_key.shared_providers(tgt_key),
            }
            if merged_series_ids:
                record["series_ids"] = merged_series_ids
            for opt_key in ("series_year", "library_section_title", "duration_ms", "file_path"):
                if origin_row.get(opt_key) is not None:
                    record[opt_key] = origin_row[opt_key]
            discrepancies.append(record)

    return discrepancies
