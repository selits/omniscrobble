"""Client for interacting with The Movie Database (TMDb) v3/v4 API.

Supports account watchlist synchronization, favorites, and 1-10 star ratings
for movies and TV series.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

import httpx

from app.clocks import Sleep, resolve_sleep
from app.config import Config
from app.services.eligibility import blocked_media_send
from app.transports import TransportFactory, create_http_client

logger = logging.getLogger("omniscrobble.tmdb_client")


class TMDbClient:
    """Asynchronous client for TMDb API."""

    BASE_URL = "https://api.themoviedb.org/3"

    def __init__(
        self,
        config: type[Config] = Config,
        api_key: Optional[str] = None,
        access_token: Optional[str] = None,
        session_id: Optional[str] = None,
        account_id: Optional[str] = None,
        client: Optional[httpx.AsyncClient] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        *,
        transport_factory: TransportFactory | None = None,
        sleep: Sleep | None = None,
    ):
        self._transport_factory = transport_factory
        self._sleep = resolve_sleep(sleep)
        self.config = config
        self.api_key = api_key or getattr(config, "TMDB_API_KEY", "") or ""
        self.access_token = (
            access_token or getattr(config, "TMDB_READ_ACCESS_TOKEN", getattr(config, "TMDB_ACCESS_TOKEN", "")) or ""
        )
        self.session_id = session_id or getattr(config, "TMDB_SESSION_ID", "") or ""
        self.account_id = account_id or getattr(config, "TMDB_ACCOUNT_ID", "") or ""
        self.account_generation = 0
        self._transport = transport
        self._external_client = client
        self._internal_client: Optional[httpx.AsyncClient] = None

    def get_client(self) -> httpx.AsyncClient:
        if self._external_client is not None:
            return self._external_client
        if self._internal_client is None or self._internal_client.is_closed:
            self._internal_client = create_http_client(
                timeout=10.0, transport_factory=self._transport_factory, transport=self._transport
            )
        return self._internal_client

    def is_configured(self) -> bool:
        """Return True if TMDb credentials (access token or api key) are present."""
        return bool(self.access_token or self.api_key)

    def is_authenticated(self) -> bool:
        """Return whether the account endpoints have a user session and application credentials."""
        return self.is_configured() and bool(self.session_id)

    def update_credentials(self, *, api_key: str, access_token: str, session_id: str) -> None:
        credentials = (api_key, access_token, session_id)
        if credentials != (self.api_key, self.access_token, self.session_id):
            self.api_key, self.access_token, self.session_id = credentials
            self.account_id = ""
            self.account_generation += 1

    def _get_headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if self.access_token:
            headers["Authorization"] = f"Bearer {self.access_token}"
        return headers

    def _get_params(self) -> dict[str, str]:
        params: dict[str, str] = {}
        if self.api_key and not self.access_token:
            params["api_key"] = self.api_key
        if self.session_id:
            params["session_id"] = self.session_id
        return params

    async def check_connection(self) -> dict[str, Any]:
        """Verify API authentication and fetch user account info if authenticated."""
        if not self.is_configured():
            return {
                "name": "TMDb",
                "configured": False,
                "authenticated": False,
                "enabled": True,
                "status": "unconfigured",
                "message": "TMDb API Key or Access Token is missing.",
            }

        client = self.get_client()
        generation = self.account_generation
        try:
            if self.is_authenticated():
                url = f"{self.BASE_URL}/account"
                params = self._get_params()
                resp = await client.get(url, headers=self._get_headers(), params=params)
                if generation != self.account_generation:
                    return {"status": "error", "message": "TMDb credentials changed during account lookup."}
                if resp.status_code == 200:
                    data = resp.json()
                    username = data.get("username", "user")
                    self.account_id = str(data.get("id", ""))
                    return {
                        "name": "TMDb",
                        "configured": True,
                        "authenticated": True,
                        "enabled": True,
                        "status": "connected",
                        "username": username,
                        "account_id": self.account_id,
                        "message": f"Connected as @{username}",
                    }

            # Otherwise, check basic API key validity via configuration endpoint
            url = f"{self.BASE_URL}/configuration"
            resp = await client.get(url, headers=self._get_headers(), params=self._get_params())
            if resp.status_code == 200:
                return {
                    "name": "TMDb",
                    "configured": True,
                    "authenticated": False,
                    "enabled": True,
                    "status": "connected_readonly",
                    "message": "Application credentials are valid. A user session is required for account access.",
                }
            return {
                "name": "TMDb",
                "configured": True,
                "authenticated": False,
                "enabled": True,
                "status": "error",
                "message": f"TMDb API returned HTTP {resp.status_code}",
            }
        except Exception as e:
            logger.error("TMDb check_connection failed: %s", e)
            return {
                "name": "TMDb",
                "configured": True,
                "authenticated": False,
                "enabled": True,
                "status": "error",
                "message": str(e),
            }

    async def sync_rating(
        self,
        media_type: str,
        tmdb_id: int | str,
        rating: float | int,
        season: Optional[int] = None,
        episode: Optional[int] = None,
    ) -> dict[str, Any]:
        """Post a 0.5 - 10.0 user rating to TMDb.

        Args:
            media_type: 'movie' | 'tv' | 'episode'
            tmdb_id: Numerical TMDb ID
            rating: 1-10 star rating
            season: Optional TV season number (for episode ratings)
            episode: Optional TV episode number (for episode ratings)
        """
        if not self.is_authenticated():
            return {"status": "error", "message": "TMDb account authentication is required to write ratings."}

        # TMDb rating is 0.5 - 10.0 in steps of 0.5
        val = max(0.5, min(10.0, float(rating)))
        if media_type == "episode" and season is not None and episode is not None:
            url = f"{self.BASE_URL}/tv/{tmdb_id}/season/{season}/episode/{episode}/rating"
        else:
            endpoint_type = "tv" if media_type in ("show", "tv") else "movie"
            url = f"{self.BASE_URL}/{endpoint_type}/{tmdb_id}/rating"
        client = self.get_client()

        try:
            if denied := blocked_media_send():
                return denied
            resp = await client.post(
                url,
                headers=self._get_headers(),
                params=self._get_params(),
                json={"value": val},
            )
            if resp.status_code in (200, 201):
                return {"status": "success", "rating": val, "tmdb_id": tmdb_id}
            return {"status": "error", "error": f"HTTP {resp.status_code}: {resp.text}"}
        except Exception as e:
            logger.error("TMDb sync_rating failed: %s", e)
            return {"status": "error", "error": str(e)}

    async def get_rated_items(self, media_type: str, max_pages: int = 500) -> list[dict[str, Any]]:
        """Fetch account-rated movies or TV shows, following TMDb pagination.

        TMDb documents account-rated movie and TV lists as paginated endpoints.
        The API's pagination is capped at 500 pages; requests stay sequential and
        abort on errors (including 429) so callers never mistake a partial scan
        for a complete library.
        """
        if media_type not in {"movie", "tv"}:
            raise ValueError("TMDb rated items support only movie and tv media types")
        if not self.is_authenticated():
            raise RuntimeError("TMDb account authentication is required to read personal ratings")
        generation = self.account_generation
        if not self.account_id:
            account = await self.check_connection()
            if account.get("status") != "connected" or not self.account_id:
                raise RuntimeError("TMDb account ID is unavailable; reconnect TMDb and try again")

        client = self.get_client()
        results: list[dict[str, Any]] = []
        page = 1
        expected_pages: int | None = None
        expected_items: int | None = None
        endpoint = "movies" if media_type == "movie" else "tv"
        page_limit = min(max(1, max_pages), 500)
        while page <= page_limit:
            if page > 1:
                await self._sleep(0.05)
            if generation != self.account_generation:
                raise RuntimeError("TMDb credentials changed during the ratings scan.")
            url = f"{self.BASE_URL}/account/{self.account_id}/rated/{endpoint}"
            response = await client.get(url, headers=self._get_headers(), params={**self._get_params(), "page": page})
            if generation != self.account_generation:
                raise RuntimeError("TMDb credentials changed during the ratings scan.")
            if response.status_code != 200:
                raise RuntimeError(f"TMDb rated {media_type} request failed with HTTP {response.status_code}")
            data = response.json()
            if not isinstance(data, dict) or not isinstance(data.get("results"), list):
                raise RuntimeError(f"TMDb rated {media_type} returned an invalid page.")
            if any(not isinstance(item, dict) for item in data["results"]):
                raise RuntimeError(f"TMDb rated {media_type} returned malformed items.")
            try:
                total_pages = int(data["total_pages"])
                returned_page = int(data["page"])
                item_count = int(data["total_results"]) if "total_results" in data else None
            except (KeyError, TypeError, ValueError) as exc:
                raise RuntimeError(f"TMDb rated {media_type} returned invalid pagination metadata.") from exc
            if total_pages == 0 and page == returned_page == 1 and not data["results"] and item_count in (None, 0):
                return []
            if (
                returned_page != page
                or total_pages < page
                or (expected_pages is not None and total_pages != expected_pages)
                or (total_pages > 1 and not data["results"])
            ):
                raise RuntimeError(f"TMDb rated {media_type} returned inconsistent pagination metadata.")
            expected_pages = total_pages
            results.extend(data["results"])
            if expected_items is not None and item_count != expected_items:
                raise RuntimeError(f"TMDb rated {media_type} returned an inconsistent item count.")
            if item_count is not None:
                expected_items = item_count
                if item_count < len(results) or (page == total_pages and item_count != len(results)):
                    raise RuntimeError(f"TMDb rated {media_type} did not contain all advertised items.")
            if total_pages > page_limit:
                raise RuntimeError(f"TMDb rated {media_type} list exceeds the {page_limit}-page scan limit")
            if page >= total_pages:
                return results
            page += 1
        raise RuntimeError(f"TMDb rated {media_type} list exceeded the {page_limit}-page scan limit")

    async def sync_watchlist(self, media_type: str, tmdb_id: int | str, watchlist: bool = True) -> dict[str, Any]:
        """Add or remove an item from the user's TMDb Watchlist."""
        if not self.is_authenticated():
            return {"status": "error", "message": "TMDb account authentication is required to update the watchlist."}

        payload = {
            "media_type": "tv" if media_type in ("show", "tv", "episode") else "movie",
            "media_id": int(tmdb_id),
            "watchlist": watchlist,
        }

        try:
            if denied := blocked_media_send():
                return denied
            if not self.account_id:
                account = await self.check_connection()
                if account.get("status") != "connected" or not self.account_id:
                    return {"status": "error", "message": "Unable to resolve the current TMDb account."}
                if denied := blocked_media_send():
                    return denied
            resp = await self.get_client().post(
                f"{self.BASE_URL}/account/{self.account_id}/watchlist",
                headers=self._get_headers(),
                params=self._get_params(),
                json=payload,
            )
            if resp.status_code in (200, 201):
                return {
                    "status": "success",
                    "action": "add" if watchlist else "remove",
                    "watchlist": watchlist,
                    "tmdb_id": tmdb_id,
                }
            return {"status": "error", "error": f"HTTP {resp.status_code}: {resp.text}"}
        except Exception as e:
            logger.error("TMDb sync_watchlist failed: %s", e)
            return {"status": "error", "error": str(e)}

    async def get_movie_details(self, tmdb_id: int | str) -> dict[str, Any] | None:
        """Fetch TMDb movie metadata (including integer runtime in minutes) when configured."""
        if not self.is_configured():
            return None
        try:
            movie_id = int(tmdb_id)
        except (TypeError, ValueError):
            return None
        if movie_id <= 0:
            return None
        url = f"{self.BASE_URL}/movie/{movie_id}"
        try:
            resp = await self.get_client().get(url, headers=self._get_headers(), params=self._get_params())
            if resp.status_code == 200:
                data = resp.json()
                return data if isinstance(data, dict) else None
        except Exception as e:
            logger.warning("TMDb get_movie_details failed for %s: %s", movie_id, e)
        return None

    async def get_episode_details(self, tmdb_id: int | str, season: int, episode: int) -> dict[str, Any] | None:
        """Fetch TMDb episode metadata (including integer runtime in minutes) when configured."""
        if not self.is_configured() or season < 0 or episode < 1:
            return None
        try:
            show_id = int(tmdb_id)
        except (TypeError, ValueError):
            return None
        if show_id <= 0:
            return None
        url = f"{self.BASE_URL}/tv/{show_id}/season/{season}/episode/{episode}"
        try:
            resp = await self.get_client().get(url, headers=self._get_headers(), params=self._get_params())
            if resp.status_code == 200:
                data = resp.json()
                return data if isinstance(data, dict) else None
        except Exception as e:
            logger.warning("TMDb get_episode_details failed for %s S%02dE%02d: %s", show_id, season, episode, e)
        return None

    async def close(self) -> None:
        if self._internal_client and not self._internal_client.is_closed:
            await self._internal_client.aclose()
            self._internal_client = None
