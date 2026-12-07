"""Compare normalized media-server records with Trakt watched state and ratings."""

from dataclasses import dataclass, field
from typing import Any

from app.media_identity import IdentityIndex, MatchIdentity, catalog_runtime_ms, episode_numbers, match_identity

Record = dict[str, Any]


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
