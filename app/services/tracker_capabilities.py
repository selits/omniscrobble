"""The existing tracker capability registry, independent of clients and execution."""

from typing import Any, Optional

TRACKER_REGISTRY: dict[str, dict[str, Any]] = {
    "trakt": {
        "id": "trakt",
        "name": "Trakt.tv",
        "category": "universal",
        "media_types": ["movie", "episode", "show"],
        "supports_realtime_scrobble": True,
        "supports_ratings": True,
        "supports_watchlist": True,
        "capabilities": ["realtime_playback", "history", "progress", "ratings", "watchlist", "collection", "search"],
        "badge_color": "#ed1c24",
        "description": "Primary cloud tracker for movies and TV series with real-time playback states.",
    },
    "simkl": {
        "id": "simkl",
        "name": "Simkl",
        "category": "universal",
        "media_types": ["movie", "episode", "show"],
        "supports_realtime_scrobble": True,
        "supports_ratings": True,
        "supports_watchlist": True,
        "capabilities": ["realtime_playback", "history", "progress", "ratings"],
        "badge_color": "#00aaff",
        "description": "Cross-tracker hub covering movies, TV shows, and anime with real-time sync.",
    },
    "tmdb": {
        "id": "tmdb",
        "name": "TMDb",
        "category": "universal",
        "media_types": ["movie", "episode", "show"],
        "supports_realtime_scrobble": False,
        "supports_ratings": True,
        "supports_watchlist": True,
        "capabilities": ["ratings", "watchlist"],
        "badge_color": "#01d277",
        "description": "The Movie Database native user watchlist, favorites, and 1-10 star ratings.",
    },
    "anilist": {
        "id": "anilist",
        "name": "AniList",
        "category": "anime",
        "media_types": ["episode", "movie", "show"],
        "supports_realtime_scrobble": False,
        "supports_ratings": True,
        "supports_watchlist": False,
        "capabilities": ["progress", "ratings", "search"],
        "badge_color": "#02a9ff",
        "description": "GraphQL-powered anime tracker with automated title matching and progress sync.",
    },
    "myanimelist": {
        "id": "myanimelist",
        "name": "MyAnimeList",
        "category": "anime",
        "media_types": ["episode", "movie", "show"],
        "supports_realtime_scrobble": False,
        "supports_ratings": True,
        "supports_watchlist": False,
        "capabilities": ["progress", "ratings", "search"],
        "badge_color": "#2e51a2",
        "description": "REST v2 anime tracking and rating sync for the premier anime community.",
    },
    "kitsu": {
        "id": "kitsu",
        "name": "Kitsu",
        "category": "anime",
        "media_types": ["episode", "movie", "show"],
        "supports_realtime_scrobble": False,
        "supports_ratings": True,
        "supports_watchlist": False,
        "capabilities": ["progress", "ratings", "search"],
        "badge_color": "#fd755c",
        "description": "JSON:API v1 anime library tracker completing the anime Big Three.",
    },
    "letterboxd": {
        "id": "letterboxd",
        "name": "Letterboxd",
        "category": "social_diary",
        "media_types": ["movie"],
        "supports_realtime_scrobble": False,
        "supports_ratings": True,
        "supports_watchlist": False,
        "capabilities": ["history", "ratings"],
        "badge_color": "#00e054",
        "description": "Social film diary with 1-click import CSV generation for completed films.",
    },
    "serializd": {
        "id": "serializd",
        "name": "Serializd",
        "category": "social_diary",
        "media_types": ["episode", "show"],
        "supports_realtime_scrobble": False,
        "supports_ratings": True,
        "supports_watchlist": False,
        "capabilities": ["history", "ratings"],
        "badge_color": "#ffbe1a",
        "description": "Social TV diary logging completed episodes and episode ratings.",
    },
    "mdblist": {
        "id": "mdblist",
        "name": "MDBList",
        "category": "lists_ratings",
        "media_types": ["movie", "episode", "show"],
        "supports_realtime_scrobble": False,
        "supports_watchlist": True,
        "supports_ratings": False,
        "capabilities": ["watchlist"],
        "badge_color": "#8b5cf6",
        "description": "Multi-source rating aggregator (Rotten Tomatoes, Metacritic, Letterboxd) and lists.",
    },
}

# Keep legacy Boolean fields aligned with the richer capability registry.
for _tracker_details in TRACKER_REGISTRY.values():
    _capabilities = set(_tracker_details["capabilities"])
    _tracker_details["supports_realtime_scrobble"] = "realtime_playback" in _capabilities
    _tracker_details["supports_ratings"] = "ratings" in _capabilities
    _tracker_details["supports_watchlist"] = "watchlist" in _capabilities
    _tracker_details["supports_history"] = "history" in _capabilities
    _tracker_details["supports_progress"] = "progress" in _capabilities
    _tracker_details["supports_collection"] = "collection" in _capabilities
    _tracker_details["supports_search"] = "search" in _capabilities


def capability_skip_reason(tracker_id: str, capability: str, media_type: Optional[str] = None) -> Optional[str]:
    """Explain why a tracker cannot receive a requested operation."""
    tracker_id = "myanimelist" if tracker_id.lower() == "mal" else tracker_id.lower()
    details = TRACKER_REGISTRY.get(tracker_id)
    if not details:
        return "This destination is not registered."
    if media_type and media_type not in details["media_types"]:
        return f"This tracker does not support {media_type} media."
    if capability not in details["capabilities"]:
        labels = {
            "realtime_playback": "live playback updates",
            "history": "watched history",
            "progress": "progress updates",
            "ratings": "rating updates",
            "watchlist": "watch-list updates",
            "collection": "collection updates",
            "search": "search",
        }
        return f"This tracker does not support {labels.get(capability, capability)}."
    return None
