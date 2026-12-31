from __future__ import annotations

import logging
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlsplit

import httpx

from app.clocks import Clock, Sleep, resolve_clock, resolve_sleep
from app.config import Config
from app.services.eligibility import blocked_media_send
from app.services.tracker_reconciliation import (
    validate_account_rating,
    validate_tracker_media,
    validate_tracker_seasons,
)
from app.transports import TransportFactory, create_http_client

logger = logging.getLogger("trakt_client")

_TRAKT_POST_OPERATIONS = {
    "/scrobble/start": "scrobble_start",
    "/scrobble/pause": "scrobble_pause",
    "/scrobble/stop": "scrobble_stop",
    "/sync/history": "history_add",
    "/sync/history/remove": "history_remove",
    "/sync/ratings": "ratings_sync",
    "/sync/collection": "collection_add",
    "/sync/watchlist": "watchlist_add",
}


COLLECTION_LIMIT_COOLDOWN_SECONDS = 3600.0
_PERMANENT_OAUTH_ERROR_CODES = frozenset({"invalid_grant", "invalid_client", "unauthorized_client", "access_denied"})
_SAFE_OAUTH_ERROR_CODES = _PERMANENT_OAUTH_ERROR_CODES | frozenset(
    {"authorization_pending", "slow_down", "expired_token"}
)


def _safe_oauth_error_code(res: httpx.Response) -> str | None:
    """Extract only known safe OAuth error codes without exposing raw provider text."""
    try:
        body = res.json()
    except (ValueError, TypeError):
        return None
    if not isinstance(body, dict):
        return None
    raw = body.get("error")
    if isinstance(raw, str) and raw in _SAFE_OAUTH_ERROR_CODES:
        return raw
    return None


def _safe_request_operation(url: str, method: str) -> str:
    """Map Trakt URLs to fixed operation names without logging paths or query values."""
    path = urlsplit(url).path.rstrip("/") or "/"
    if method == "POST":
        for suffix, operation in _TRAKT_POST_OPERATIONS.items():
            if path.endswith(suffix):
                return operation
        return "api_post"
    if path.startswith("/search/"):
        return "catalog_search"
    if path.startswith("/users/me"):
        return "account_profile_read"
    if path.startswith("/sync/"):
        return "library_sync_read"
    return "api_get"


def _retry_delay(retry_after: Optional[str], attempt: int, *, clock: Clock | None = None) -> float:
    """Honor Trakt's Retry-After value; otherwise use bounded exponential backoff."""
    if retry_after:
        try:
            return max(0.0, float(retry_after))
        except (TypeError, ValueError):
            try:
                retry_at = parsedate_to_datetime(retry_after)
                if retry_at.tzinfo is None:
                    retry_at = retry_at.replace(tzinfo=timezone.utc)
                return max(
                    0.0, (retry_at - datetime.fromtimestamp(resolve_clock(clock)(), timezone.utc)).total_seconds()
                )
            except (TypeError, ValueError, OverflowError):
                pass
    return float(min(30, 2**attempt))


class TraktClient:
    def __init__(
        self,
        config: type[Config] = Config,
        tokens_file: Optional[Path] = None,
        client: Optional[httpx.AsyncClient] = None,
        client_id: Optional[str] = None,
        client_secret: Optional[str] = None,
        *,
        settings: Any = None,
        crypto: Any = None,
        clock: Clock | None = None,
        transport_factory: TransportFactory | None = None,
        sleep: Sleep | None = None,
    ):
        self._transport_factory = transport_factory
        self._sleep = resolve_sleep(sleep)
        self._clock = resolve_clock(clock)
        self.config = config
        self._settings = settings
        self._crypto = crypto
        try:
            stored_creds = self.settings.get_tracker_credentials("trakt", mask=False)
        except Exception:
            stored_creds = {}
        self.client_id = client_id or stored_creds.get("client_id") or getattr(config, "TRAKT_CLIENT_ID", "")
        self.client_secret = (
            client_secret or stored_creds.get("client_secret") or getattr(config, "TRAKT_CLIENT_SECRET", "")
        )
        self.api_url = getattr(config, "TRAKT_API_URL", "https://api.trakt.tv")
        self.tokens_file = tokens_file if tokens_file is not None else config.TRAKT_TOKENS_FILE
        self._tokens: Optional[dict[str, Any]] = None
        self.last_http_status: int | None = None
        self.account_generation = 0
        self._external_client = client is not None
        self._http_client: Optional[httpx.AsyncClient] = client
        self.access_token: Optional[str] = None
        self._reauth_required: bool = False
        self._refresh_failure_reason: str | None = None
        self._refresh_failure_status: int | None = None
        self._refresh_blocked_for_token: str | None = None
        self._collection_limit_until: float | None = None

    @property
    def settings(self) -> Any:
        if self._settings is not None:
            return self._settings
        from app.services.settings_manager import settings_mgr

        return settings_mgr

    @property
    def crypto(self) -> Any:
        if self._crypto is not None:
            return self._crypto
        from app.services.crypto_manager import crypto_mgr

        return crypto_mgr

    def update_credentials(self, client_id: Optional[str] = None, client_secret: Optional[str] = None) -> None:
        """Update client credentials in-memory dynamically."""
        if client_id is not None:
            self.client_id = client_id
        if client_secret is not None:
            self.client_secret = client_secret

    @property
    def effective_client_id(self) -> str:
        if self.client_id:
            return self.client_id
        try:
            val = self.settings.get_tracker_credentials("trakt", mask=False).get("client_id", "")
            if val:
                return str(val)
        except Exception:
            pass
        return str(getattr(self.config, "TRAKT_CLIENT_ID", ""))

    @property
    def effective_client_secret(self) -> str:
        if self.client_secret:
            return self.client_secret
        try:
            val = self.settings.get_tracker_credentials("trakt", mask=False).get("client_secret", "")
            if val:
                return str(val)
        except Exception:
            pass
        return str(getattr(self.config, "TRAKT_CLIENT_SECRET", ""))

    def is_enabled(self) -> bool:
        """Check if Trakt tracking is enabled in dynamic settings or configuration."""
        try:
            return bool(self.settings.is_tracker_enabled("trakt"))
        except Exception:
            return bool(getattr(self.config, "TRAKT_ENABLED", True))

    def _clear_reauth_state(self) -> None:
        self._reauth_required = False
        self._refresh_failure_reason = None
        self._refresh_failure_status = None
        self._refresh_blocked_for_token = None

    def delete_tokens(self) -> None:
        """Clear tokens from memory and delete tokens file from disk."""
        self.account_generation += 1
        self._tokens = None
        self.access_token = None
        self._clear_reauth_state()
        self._collection_limit_until = None
        if self.tokens_file.exists():
            try:
                self.tokens_file.unlink()
                logger.info(f"Successfully deleted Trakt tokens file: {self.tokens_file}")
            except Exception as e:
                logger.error(f"Failed to delete Trakt tokens file {self.tokens_file}: {e}")

    def get_client(self) -> httpx.AsyncClient:
        if self._http_client is None or self._http_client.is_closed:
            self._http_client = create_http_client(timeout=15.0, transport_factory=self._transport_factory)
            self._external_client = False
        return self._http_client

    async def close(self) -> None:
        if not self._external_client and self._http_client and not self._http_client.is_closed:
            await self._http_client.aclose()

    async def _get_headers(self, authenticated: bool = True) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "trakt-api-version": "2",
            "trakt-api-key": self.effective_client_id,
        }
        if authenticated:
            token = await self.get_valid_token()
            if token:
                headers["Authorization"] = f"Bearer {token}"
        return headers

    def load_tokens(self) -> Optional[dict[str, Any]]:
        if self._tokens:
            return self._tokens
        if self.tokens_file.exists():
            try:
                raw_tokens = self.crypto.read_secure_json(self.tokens_file)
                self._tokens = raw_tokens if isinstance(raw_tokens, dict) else None
                if self._tokens:
                    self.account_generation += 1
                return self._tokens
            except Exception as e:
                logger.error(f"Error loading Trakt tokens from {self.tokens_file}: {e}")
        return None

    def save_tokens(self, tokens: dict[str, Any], *, refreshed: bool = False) -> None:
        if not refreshed:
            self.account_generation += 1
            self._collection_limit_until = None
        self._clear_reauth_state()
        self._tokens = tokens
        self.crypto.write_secure_json(self.tokens_file, tokens)
        logger.info(f"Successfully saved Trakt tokens to {self.tokens_file}")

    def is_authenticated(self) -> bool:
        if self.access_token:
            return True
        tokens = self.load_tokens()
        return bool(tokens and tokens.get("access_token"))

    def get_token_info(self) -> dict[str, Any]:
        """Return token status, health, and remaining days until auto-renewal."""
        if self.access_token:
            return {
                "status": "healthy",
                "healthy": True,
                "days_remaining": 90,
                "linked": True,
                "authenticated": True,
                "refreshable": False,
                "reauth_required": False,
                "auth_state": "authenticated",
            }
        tokens = self.load_tokens()
        if not tokens or not tokens.get("access_token"):
            return {
                "status": "none",
                "healthy": False,
                "days_remaining": 0,
                "linked": False,
                "authenticated": False,
                "refreshable": False,
                "reauth_required": False,
                "auth_state": "unlinked",
            }

        has_refresh = bool(tokens.get("refresh_token"))
        created_at = tokens.get("created_at", 0)
        expires_in = tokens.get("expires_in", 0)
        has_expiry = bool(created_at and expires_in)
        seconds_remaining = ((created_at + expires_in) - self._clock()) if has_expiry else None
        days_remaining = max(0, int(seconds_remaining // 86400)) if seconds_remaining is not None else 0

        if self._reauth_required:
            is_expired = seconds_remaining is not None and seconds_remaining <= 0
            info: dict[str, Any] = {
                "status": "expired" if is_expired else "reauth_required",
                "healthy": False,
                "days_remaining": days_remaining,
                "linked": True,
                "authenticated": True,
                "refreshable": False,
                "reauth_required": True,
                "auth_state": "reauth_required",
                "reason": self._refresh_failure_reason,
            }
            if has_expiry:
                info["created_at"] = created_at
                info["expires_in"] = expires_in
            return info

        if not has_expiry:
            return {
                "status": "healthy",
                "healthy": True,
                "days_remaining": 90,
                "linked": True,
                "authenticated": True,
                "refreshable": has_refresh,
                "reauth_required": False,
                "auth_state": "authenticated",
            }

        assert seconds_remaining is not None
        if seconds_remaining <= 0:
            return {
                "status": "expired",
                "healthy": False,
                "days_remaining": 0,
                "created_at": created_at,
                "expires_in": expires_in,
                "linked": True,
                "authenticated": True,
                "refreshable": has_refresh,
                "reauth_required": not has_refresh,
                "auth_state": "expired" if has_refresh else "reauth_required",
            }

        return {
            "status": "healthy",
            "healthy": True,
            "days_remaining": days_remaining,
            "created_at": created_at,
            "expires_in": expires_in,
            "linked": True,
            "authenticated": True,
            "refreshable": has_refresh,
            "reauth_required": False,
            "auth_state": "refreshable" if (seconds_remaining <= 86400 and has_refresh) else "authenticated",
        }

    async def get_valid_token(self) -> Optional[str]:
        if self.access_token:
            return self.access_token
        tokens = self.load_tokens()
        if not tokens:
            return None

        access_token = tokens.get("access_token")
        created_at = tokens.get("created_at", 0)
        expires_in = tokens.get("expires_in", 0)
        now = self._clock()

        # If token expires within 24 hours (or is expired), refresh it
        if created_at and expires_in and (now >= created_at + expires_in - 86400):
            logger.info("Trakt access token near expiry, refreshing...")
            refreshed = await self.refresh_token()
            if refreshed:
                return refreshed.get("access_token")
            return access_token

        return access_token

    # ------------------ OAuth Device Code Flow ------------------

    async def generate_device_code(self) -> dict[str, Any]:
        """Request a device code from Trakt."""
        cid = self.effective_client_id
        if not cid:
            raise ValueError("TRAKT_CLIENT_ID is not configured in Settings Hub or .env")

        url = f"{self.api_url}/oauth/device/code"
        client = self.get_client()
        res = await client.post(url, json={"client_id": cid})
        if res.status_code != 200:
            raise RuntimeError(f"Failed to generate device code ({res.status_code}): {res.text}")
        data: dict[str, Any] = res.json()
        return data

    async def poll_for_token(self, device_code: str) -> dict[str, Any]:
        """Poll Trakt token endpoint for user approval of device code.

        Returns tokens dict when approved, or raises an exception.
        """
        cid = self.effective_client_id
        csec = self.effective_client_secret
        if not cid or not csec:
            raise ValueError(
                "TRAKT_CLIENT_ID and TRAKT_CLIENT_SECRET are required for authentication. "
                "Please configure them in Settings Hub or .env."
            )

        url = f"{self.api_url}/oauth/device/token"
        payload = {
            "code": device_code,
            "client_id": cid,
            "client_secret": csec,
        }
        client = self.get_client()
        res = await client.post(url, json=payload)

        if res.status_code == 200:
            tokens: dict[str, Any] = res.json()
            if "created_at" not in tokens:
                tokens["created_at"] = int(self._clock())
            self.save_tokens(tokens)
            return tokens
        elif res.status_code == 400:
            logger.debug("Trakt OAuth device poll pending (operation=oauth_device_poll, HTTP 400).")
            return {"status": "pending"}
        elif res.status_code == 401:
            raise PermissionError(
                f"Invalid client credentials ({res.status_code}). "
                "Please verify your Trakt Client ID and Client Secret in Settings Hub."
            )
        elif res.status_code == 404:
            raise RuntimeError("Invalid device code.")
        elif res.status_code == 409:
            raise RuntimeError("Device code has already been used.")
        elif res.status_code == 410:
            raise TimeoutError("Device code has expired. Please request a new one.")
        elif res.status_code == 418:
            raise PermissionError("User denied the authorization request on Trakt.")
        elif res.status_code == 429:
            logger.warning("Trakt rate limit encountered during oauth_device_poll (HTTP 429).")
            return {"status": "slow_down"}
        else:
            logger.warning("Trakt OAuth device poll failed (operation=oauth_device_poll, HTTP %s).", res.status_code)
            raise RuntimeError(f"Unexpected status from Trakt ({res.status_code}).")

    async def refresh_token(self) -> Optional[dict[str, Any]]:
        """Refresh single-use OAuth access/refresh tokens."""
        tokens = self.load_tokens()
        refresh_tok = tokens.get("refresh_token") if isinstance(tokens, dict) else None
        if not tokens or not refresh_tok:
            logger.error("No refresh token available.")
            return None

        if self._reauth_required and self._refresh_blocked_for_token == refresh_tok:
            logger.info(
                "Skipping Trakt token refresh (operation=oauth_token_refresh); "
                "credentials were permanently rejected and require reauthorization."
            )
            return None

        cid = self.effective_client_id
        csec = self.effective_client_secret
        if not cid or not csec:
            logger.error("TRAKT_CLIENT_ID and TRAKT_CLIENT_SECRET are required for token refresh.")
            return None

        url = f"{self.api_url}/oauth/token"
        payload = {
            "refresh_token": refresh_tok,
            "client_id": cid,
            "client_secret": csec,
            "redirect_uri": "urn:ietf:wg:oauth:2.0:oob",
            "grant_type": "refresh_token",
        }
        client = self.get_client()
        generation = self.account_generation
        try:
            res = await client.post(url, json=payload)
            if res.status_code == 200:
                if generation != self.account_generation:
                    return None
                new_tokens: dict[str, Any] = res.json()
                if "created_at" not in new_tokens:
                    new_tokens["created_at"] = int(self._clock())
                self._clear_reauth_state()
                self.save_tokens(new_tokens, refreshed=True)
                return new_tokens
            if res.status_code in (400, 401):
                err_code = _safe_oauth_error_code(res)
                self._reauth_required = True
                self._refresh_failure_status = res.status_code
                self._refresh_failure_reason = err_code or f"http_{res.status_code}"
                self._refresh_blocked_for_token = str(refresh_tok)
                logger.warning(
                    "Trakt OAuth token refresh permanently rejected "
                    "(operation=oauth_token_refresh, HTTP %s, error=%s); reauthorization required.",
                    res.status_code,
                    self._refresh_failure_reason,
                )
                return None
            logger.warning(
                "Trakt OAuth token refresh failed transiently (operation=oauth_token_refresh, HTTP %s).",
                res.status_code,
            )
            return None
        except Exception as e:
            logger.error("Network error during Trakt oauth_token_refresh (%s).", type(e).__name__)
            return None

    # ------------------ Scrobbling & History Endpoints ------------------

    def _prepare_scrobble_payload(
        self,
        media_payload: Any,
        progress: Optional[float] = None,
    ) -> dict[str, Any]:
        """Convert ParsedMedia or dict to Trakt scrobble payload format."""
        if hasattr(media_payload, "to_trakt_scrobble_payload"):
            payload: dict[str, Any] = media_payload.to_trakt_scrobble_payload()
            if progress is not None:
                payload["progress"] = round(float(progress), 1)
            return payload
        if isinstance(media_payload, dict):
            result: dict[str, Any] = dict(media_payload)
            if progress is not None:
                result["progress"] = round(float(progress), 1)
            return result
        return {}

    async def scrobble_start(self, media_payload: Any, progress: Optional[float] = None) -> dict[str, Any]:
        """POST /scrobble/start - Notify Trakt playback started."""
        url = f"{self.api_url}/scrobble/start"
        payload = self._prepare_scrobble_payload(media_payload, progress)
        return await self._post_authenticated(url, payload)

    async def scrobble_pause(self, media_payload: Any, progress: Optional[float] = None) -> dict[str, Any]:
        """POST /scrobble/pause - Notify Trakt playback paused."""
        url = f"{self.api_url}/scrobble/pause"
        payload = self._prepare_scrobble_payload(media_payload, progress)
        # Trakt rejects pause events below 1% progress. Plex can emit a
        # transient 0% pause while switching between playback items.
        if float(payload.get("progress", 0.0) or 0.0) < 1.0:
            return {"status": "skipped", "reason": "Trakt requires at least 1.0% progress to pause"}
        return await self._post_authenticated(url, payload)

    async def scrobble_stop(self, media_payload: Any, progress: Optional[float] = None) -> dict[str, Any]:
        """POST /scrobble/stop - Notify Trakt playback stopped.

        Marks as watched if progress >= 80%.
        """
        url = f"{self.api_url}/scrobble/stop"
        payload = self._prepare_scrobble_payload(media_payload, progress)
        wire_progress = payload.get("progress")
        if (
            isinstance(wire_progress, bool)
            or not isinstance(wire_progress, (int, float))
            or not 1 <= wire_progress <= 100
        ):
            return {"status": "skipped", "reason": "Trakt stop requires progress between 1.0% and 100.0%"}
        return await self._post_authenticated(url, payload)

    async def sync_history(self, sync_payload: dict[str, Any]) -> dict[str, Any]:
        """POST /sync/history - Directly mark episodes/movies as watched in Trakt history."""
        url = f"{self.api_url}/sync/history"
        return await self._post_authenticated(url, sync_payload)

    async def remove_history(self, remove_payload: dict[str, Any]) -> dict[str, Any]:
        """POST /sync/history/remove - Remove episodes/movies from Trakt watched history."""
        url = f"{self.api_url}/sync/history/remove"
        return await self._post_authenticated(url, remove_payload)

    async def sync_ratings(self, rating_payload: dict[str, Any]) -> dict[str, Any]:
        """POST /sync/ratings - Rate movies, shows, or episodes on Trakt."""
        url = f"{self.api_url}/sync/ratings"
        return await self._post_authenticated(url, rating_payload)

    async def sync_collection(self, collection_payload: dict[str, Any]) -> dict[str, Any]:
        """POST /sync/collection - Add movies, shows, or episodes to user's Trakt collection."""
        denied = blocked_media_send()
        if denied:
            return denied
        if self._collection_limit_until is not None:
            if self._clock() < self._collection_limit_until:
                logger.info("Skipping Trakt collection add; collection_limit_reached cooldown active.")
                return {
                    "status": 420,
                    "code": "collection_limit_reached",
                    "error": "collection_limit_reached",
                    "suppressed": True,
                }
            self._collection_limit_until = None
        url = f"{self.api_url}/sync/collection"
        result = await self._post_authenticated(url, collection_payload)
        if isinstance(result, dict) and result.get("code") == "collection_limit_reached":
            self._collection_limit_until = self._clock() + COLLECTION_LIMIT_COOLDOWN_SECONDS
        return result

    async def sync_watchlist(self, watchlist_payload: dict[str, Any]) -> dict[str, Any]:
        """POST /sync/watchlist - Add movies, shows, or seasons/episodes to user's Trakt watchlist."""
        url = f"{self.api_url}/sync/watchlist"
        return await self._post_authenticated(url, watchlist_payload)

    async def get_watched_movies(self) -> list[dict[str, Any]]:
        """Fetch watched movies with catalog runtimes for the duration rule."""
        return await self._get_watched("movies", extended="full")

    async def get_watched_shows(self) -> list[dict[str, Any]]:
        """Fetch watched shows with their season and episode progress."""
        return await self._get_watched("shows", extended="progress")

    async def _get_watched(self, kind: str, *, extended: str) -> list[dict[str, Any]]:
        rows = await self._get_sync_snapshot(
            f"/sync/watched/{kind}", "watched history", {"extended": extended}, require_pagination=True
        )
        media_type = kind.removesuffix("s")
        for row in rows:
            validate_tracker_media(row.get(media_type), media_type, "Trakt watched history")
            if media_type == "show":
                validate_tracker_seasons(row.get("seasons"), "Trakt watched history")
        return rows

    async def _get_sync_snapshot(
        self, path: str, label: str, params: dict[str, Any], *, require_pagination: bool = False
    ) -> list[dict[str, Any]]:
        url = f"{self.api_url}{path}"
        rows = []
        page, page_count = 1, 1
        expected_items: int | None = None
        while page <= page_count:
            pagination: dict[str, str] = {}
            response = await self._get_authenticated(url, params={**params, "page": page}, pagination=pagination)
            if not isinstance(response, list) or any(not isinstance(row, dict) for row in response):
                raise RuntimeError(f"Could not read the complete {label} from Trakt.")
            rows.extend(response)
            if page == 1 and not pagination and not require_pagination:
                return rows
            try:
                reported_count = int(pagination["page_count"])
                returned_page = int(pagination["page"])
                item_count = int(pagination["item_count"]) if "item_count" in pagination else None
            except KeyError as exc:
                raise RuntimeError(f"Trakt {label} returned incomplete pagination metadata.") from exc
            except ValueError as exc:
                raise RuntimeError(f"Trakt {label} returned invalid pagination.") from exc
            if returned_page != page or not 0 <= reported_count <= 10_000:
                raise RuntimeError(f"Trakt {label} returned inconsistent pagination.")
            if (page > 1 and reported_count != page_count) or (response and reported_count == 0):
                raise RuntimeError(f"Trakt {label} returned inconsistent pagination.")
            if not response and reported_count > 1:
                raise RuntimeError(f"Trakt {label} returned an empty page within a paginated snapshot.")
            if expected_items is not None and item_count != expected_items:
                raise RuntimeError(f"Trakt {label} returned an inconsistent item count.")
            if item_count is not None:
                expected_items = item_count
                if item_count < len(rows) or (page >= reported_count and item_count != len(rows)):
                    raise RuntimeError(f"Trakt {label} did not contain all advertised items.")
            page_count = reported_count
            page += 1
        return rows

    async def get_ratings(self, media_type: Optional[str] = None) -> list[dict[str, Any]]:
        """GET /sync/ratings/{type} - Fetch user's star ratings from Trakt."""
        rows, rejected = await self.get_ratings_for_reconciliation(media_type)
        if rejected:
            raise RuntimeError("Trakt ratings snapshot contains entries with invalid media identity or rating.")
        return rows

    async def get_ratings_for_reconciliation(
        self, media_type: Optional[str] = None
    ) -> tuple[list[dict[str, Any]], int]:
        """Return usable ratings and a count of unusable rows from a complete snapshot."""
        subpath = f"/{media_type}" if media_type in ("movies", "shows", "seasons", "episodes") else ""
        rows = await self._get_sync_snapshot(f"/sync/ratings{subpath}", "ratings snapshot", {})
        valid_rows = []
        rejected = 0
        for row in rows:
            try:
                if not isinstance(row, dict):
                    raise RuntimeError("Invalid rating row.")
                kind = subpath[1:].removesuffix("s") if subpath else row.get("type")
                if kind not in ("movie", "show", "season", "episode"):
                    raise RuntimeError("Invalid media type.")
                validate_tracker_media(row.get(kind), kind, "Trakt ratings snapshot")
                validate_account_rating(row.get("rating"), "Trakt ratings snapshot")
            except RuntimeError:
                rejected += 1
                continue
            valid_rows.append(row)
        return valid_rows, rejected

    async def get_watchlist(self, media_type: str = "movies") -> list[dict[str, Any]]:
        """GET /sync/watchlist/{type} - Fetch user's Trakt watchlist items (movies or shows)."""
        subpath = f"/{media_type}" if media_type in ("movies", "shows", "seasons", "episodes") else "/movies"
        url = f"{self.api_url}/sync/watchlist{subpath}"
        res = await self._get_authenticated(url)
        return res if isinstance(res, list) else []

    async def get_user_lists(self) -> list[dict[str, Any]]:
        """GET /users/me/lists - Fetch custom lists owned by the authenticated Trakt user."""
        url = f"{self.api_url}/users/me/lists"
        res = await self._get_authenticated(url)
        return res if isinstance(res, list) else []

    async def get_list_items(
        self, list_slug: str, media_type: str = "movies", *, username: str | None = None
    ) -> list[dict[str, Any]]:
        """GET /users/{owner}/lists/{slug}/items/{type} - Fetch items from a custom Trakt list."""
        slug = str(list_slug or "").strip()
        if not slug or "/" in slug or "\\" in slug or ".." in slug or any(ch.isspace() for ch in slug):
            raise ValueError("Invalid Trakt list slug.")
        owner = str(username or "me").strip() or "me"
        if "/" in owner or "\\" in owner or ".." in owner or any(ch.isspace() for ch in owner):
            raise ValueError("Invalid Trakt username.")
        subpath = media_type if media_type in ("movies", "shows", "seasons", "episodes") else "movies"
        url = f"{self.api_url}/users/{owner}/lists/{slug}/items/{subpath}"
        res = await self._get_authenticated(url)
        return res if isinstance(res, list) else []

    async def get_user_settings(self) -> Optional[dict[str, Any]]:
        """GET /users/settings - Retrieve authenticated user profile information."""
        if not self.is_authenticated():
            return None
        url = f"{self.api_url}/users/settings"
        headers = await self._get_headers(authenticated=True)
        client = self.get_client()
        try:
            res = await client.get(url, headers=headers)
            if res.status_code == 200:
                settings_data: dict[str, Any] = res.json()
                return settings_data
            elif res.status_code == 401:
                refreshed = await self.refresh_token()
                if refreshed:
                    headers = await self._get_headers(authenticated=True)
                    retry_res = await client.get(url, headers=headers)
                    if retry_res.status_code == 200:
                        retry_data: dict[str, Any] = retry_res.json()
                        return retry_data
        except Exception as e:
            logger.warning(f"Failed to fetch user settings from Trakt: {e}")
        return None

    async def search_show(self, title: str, year: Optional[int] = None) -> list[dict[str, Any]]:
        """Fallback search for a show by title/year."""
        url = f"{self.api_url}/search/show"
        params: dict[str, Any] = {"query": title}
        if year:
            params["years"] = str(year)
        try:
            client = self.get_client()
            headers = await self._get_headers(authenticated=False)
            res = await client.get(url, headers=headers, params=params)
            if res.status_code == 200:
                shows: list[dict[str, Any]] = res.json()
                return shows
        except Exception as e:
            logger.warning(f"Error searching show '{title}': {e}")
        return []

    async def search_movie(self, title: str, year: Optional[int] = None) -> list[dict[str, Any]]:
        """Fallback search for a movie by title/year."""
        url = f"{self.api_url}/search/movie"
        params: dict[str, Any] = {"query": title}
        if year:
            params["years"] = str(year)
        try:
            client = self.get_client()
            headers = await self._get_headers(authenticated=False)
            res = await client.get(url, headers=headers, params=params)
            if res.status_code == 200:
                movies: list[dict[str, Any]] = res.json()
                return movies
        except Exception as e:
            logger.warning(f"Error searching movie '{title}': {e}")
        return []

    async def search_media(
        self, query: str, media_type: Optional[str] = None, *, extended: str | None = "full"
    ) -> list[dict[str, Any]]:
        """Search Trakt catalog for movies and/or shows."""
        type_path = media_type if media_type in ("movie", "show", "episode") else "movie,show"
        url = f"{self.api_url}/search/{type_path}"
        params: dict[str, Any] = {"query": query, "limit": 10}
        if extended:
            params["extended"] = extended
        try:
            client = self.get_client()
            headers = await self._get_headers(authenticated=False)
            res = await client.get(url, headers=headers, params=params)
            if res.status_code == 200:
                results: list[dict[str, Any]] = res.json()
                return results
        except Exception as e:
            logger.warning(f"Error searching media '{query}': {e}")
        return []

    async def get_movie_details(self, id_or_slug: str | int) -> dict[str, Any] | None:
        """Fetch full Trakt movie metadata (including integer runtime in minutes)."""
        target = str(id_or_slug).strip()
        if not target:
            return None
        url = f"{self.api_url}/movies/{target}"
        try:
            client = self.get_client()
            headers = await self._get_headers(authenticated=False)
            res = await client.get(url, headers=headers, params={"extended": "full"})
            if res.status_code == 200:
                data = res.json()
                return data if isinstance(data, dict) else None
        except Exception as e:
            logger.warning(f"Error fetching Trakt movie details for '{target}': {e}")
        return None

    async def get_show_details(self, id_or_slug: str | int) -> dict[str, Any] | None:
        """Fetch full Trakt show metadata (including status such as 'ended' or 'canceled')."""
        target = str(id_or_slug).strip()
        if not target:
            return None
        url = f"{self.api_url}/shows/{target}"
        try:
            client = self.get_client()
            headers = await self._get_headers(authenticated=False)
            res = await client.get(url, headers=headers, params={"extended": "full"})
            if res.status_code == 200:
                data = res.json()
                return data if isinstance(data, dict) else None
        except Exception as e:
            logger.warning(f"Error fetching Trakt show details for '{target}': {e}")
        return None

    async def get_show_watched_progress(self, id_or_slug: str | int) -> dict[str, Any] | None:
        """GET /shows/{id}/progress/watched - Fetch watched completion progress for a show."""
        target = str(id_or_slug).strip()
        if not target:
            return None
        url = f"{self.api_url}/shows/{target}/progress/watched"
        try:
            data = await self._get_authenticated(
                url,
                params={"hidden": "false", "specials": "false", "count_specials": "false"},
            )
            return data if isinstance(data, dict) else None
        except Exception as e:
            logger.warning(f"Error fetching Trakt show watched progress for '{target}': {e}")
        return None

    async def get_episode_details(self, show_id_or_slug: str | int, season: int, episode: int) -> dict[str, Any] | None:
        """Fetch full Trakt episode metadata (including integer runtime in minutes)."""
        target = str(show_id_or_slug).strip()
        if not target or season < 0 or episode < 1:
            return None
        url = f"{self.api_url}/shows/{target}/seasons/{season}/episodes/{episode}"
        try:
            client = self.get_client()
            headers = await self._get_headers(authenticated=False)
            res = await client.get(url, headers=headers, params={"extended": "full"})
            if res.status_code == 200:
                data = res.json()
                return data if isinstance(data, dict) else None
        except Exception as e:
            logger.warning(f"Error fetching Trakt episode details for '{target}' S{season:02d}E{episode:02d}: {e}")
        return None

    async def lookup_by_external_id(
        self,
        id_type: str,
        id_value: str | int,
        *,
        media_type: str | None = None,
    ) -> list[dict[str, Any]]:
        """Look up Trakt catalog entries by canonical external ID (imdb, tmdb, tvdb)."""
        provider = str(id_type or "").strip().lower()
        value = str(id_value).strip()
        if provider not in {"imdb", "tmdb", "tvdb"} or not value:
            return []
        url = f"{self.api_url}/search/{provider}/{value}"
        params: dict[str, Any] = {"extended": "full"}
        if media_type in {"movie", "show", "episode"}:
            params["type"] = media_type
        try:
            client = self.get_client()
            headers = await self._get_headers(authenticated=False)
            res = await client.get(url, headers=headers, params=params)
            if res.status_code == 200:
                data = res.json()
                return data if isinstance(data, list) else []
        except Exception as e:
            logger.warning(f"Error looking up Trakt ID {provider}:{value}: {e}")
        return []

    async def _post_authenticated(
        self,
        url: str,
        data: dict[str, Any],
        retry_auth: bool = True,
        *,
        last_rejection: int | None = None,
    ) -> dict[str, Any]:
        client = self.get_client()

        for attempt in range(3):
            headers = await self._get_headers(authenticated=True)
            denied = blocked_media_send()
            if denied:
                if last_rejection is None:
                    return denied
                error = "Trakt request was rate limited" if last_rejection == 429 else "Trakt authentication rejected"
                return {"error": error, "status": last_rejection, "retry_blocked": denied["reason"]}
            try:
                res = await client.post(url, headers=headers, json=data)
                self.last_http_status = res.status_code
            except httpx.RequestError as exc:
                self.last_http_status = 503
                logger.error(f"HTTP error contacting Trakt at {url}: {exc}")
                return {"error": str(exc), "status": 503}

            if res.status_code == 204:
                return {"status": 204}
            if res.status_code in (200, 201):
                body: dict[str, Any] = res.json()
                return body
            elif res.status_code == 409:
                # Trakt returns 409 if already scrobbled or conflict
                logger.info(f"Trakt 409 Conflict/Already scrobbled for {url}")
                return {"action": "conflict", "status": 409}
            elif res.status_code == 401 and retry_auth:
                logger.warning("Trakt 401 Unauthorized encountered. Attempting token refresh...")
                refreshed = await self.refresh_token()
                if refreshed:
                    # Retry once with refreshed credentials
                    return await self._post_authenticated(url, data, retry_auth=False, last_rejection=401)
                else:
                    return {"error": "Authentication failed (token refresh failed)", "status": 401}
            elif res.status_code == 429:
                last_rejection = 429
                wait_time = _retry_delay(res.headers.get("Retry-After"), attempt, clock=self._clock)
                logger.warning(f"Trakt rate limit (429) on {url}. Waiting {wait_time}s (attempt {attempt + 1}/3)...")
                await self._sleep(wait_time)
                continue
            elif res.status_code == 420 and url.endswith("/sync/collection"):
                try:
                    body = res.json()
                except (ValueError, TypeError):
                    body = {}
                error_code = body.get("error") or body.get("error_code") if isinstance(body, dict) else None
                if error_code == "collection_limit_reached":
                    logger.warning("Trakt collection limit reached; collection add was rejected.")
                    return {
                        "status": 420,
                        "code": "collection_limit_reached",
                        "error": "collection_limit_reached",
                    }
                logger.error("Trakt collection request failed with HTTP 420.")
                return {"status": 420, "error": "Trakt collection request failed (HTTP 420)."}
            else:
                operation = _safe_request_operation(url, "POST")
                logger.warning("Trakt request failed (HTTP %s) during %s.", res.status_code, operation)
                return {"error": res.text, "status": res.status_code}

        return {"error": "Trakt rate limit exceeded after retries", "status": 429}

    async def _get_authenticated(
        self,
        url: str,
        params: Optional[dict[str, Any]] = None,
        retry_auth: bool = True,
        *,
        pagination: dict[str, str] | None = None,
    ) -> Any:
        client = self.get_client()

        for attempt in range(3):
            headers = await self._get_headers(authenticated=True)
            try:
                res = await client.get(url, headers=headers, params=params)
            except httpx.RequestError as exc:
                logger.error(f"HTTP error contacting Trakt at {url}: {exc}")
                return {"error": str(exc), "status": 503}

            if res.status_code == 200:
                if pagination is not None:
                    for key in ("page", "page-count", "item-count"):
                        if value := res.headers.get(f"X-Pagination-{key}"):
                            pagination[key.replace("-", "_")] = value
                return res.json()
            elif res.status_code == 401 and retry_auth:
                logger.warning("Trakt 401 Unauthorized encountered on GET. Attempting token refresh...")
                refreshed = await self.refresh_token()
                if refreshed:
                    return await self._get_authenticated(url, params=params, retry_auth=False, pagination=pagination)
                else:
                    return {"error": "Authentication failed (token refresh failed)", "status": 401}
            elif res.status_code == 429:
                wait_time = _retry_delay(res.headers.get("Retry-After"), attempt, clock=self._clock)
                logger.warning(f"Trakt rate limit (429) on {url}. Waiting {wait_time}s (attempt {attempt + 1}/3)...")
                await self._sleep(wait_time)
                continue
            else:
                operation = _safe_request_operation(url, "GET")
                logger.warning("Trakt request failed (HTTP %s) during %s.", res.status_code, operation)
                return {"error": res.text, "status": res.status_code}

        return {"error": "Trakt rate limit exceeded after retries", "status": 429}
