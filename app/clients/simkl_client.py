"""Simkl REST API client for Omniscrobble multi-tracker dispatch.

Handles OAuth Device PIN flow, token persistence, connection validation,
and real-time scrobble (start, pause, stop) and history/ratings sync.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections import deque
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import httpx

from app.clocks import Clock, resolve_clock
from app.config import Config
from app.media_identity import split_release_year
from app.plex_parser import ParsedMedia
from app.services.eligibility import blocked_media_send
from app.services.result_normalizer import simkl_history_result
from app.transports import TransportFactory, create_http_client

logger = logging.getLogger("omniscrobble.simkl")

_DELIVERY_OPERATIONS = {
    "/scrobble/start": "scrobble_start",
    "/scrobble/pause": "scrobble_pause",
    "/scrobble/stop": "scrobble_stop",
    "/sync/history": "history_add",
    "/sync/history/remove": "history_remove",
    "/sync/ratings": "ratings_sync",
}
_PLAYBACK_ID_REJECTION_TTL_SECONDS = 300.0
_MAX_PLAYBACK_ID_REJECTIONS = 128
_PERMANENT_OAUTH_ERROR_CODES = frozenset({"invalid_grant", "invalid_client", "unauthorized_client", "access_denied"})
_SAFE_OAUTH_ERROR_CODES = _PERMANENT_OAUTH_ERROR_CODES | frozenset(
    {"authorization_pending", "slow_down", "expired_token"}
)


def _safe_oauth_error_code(resp: httpx.Response) -> str | None:
    """Extract only known safe OAuth error codes without exposing raw provider text."""
    try:
        body = resp.json()
    except (ValueError, TypeError):
        return None
    if not isinstance(body, dict):
        return None
    raw = body.get("error")
    if isinstance(raw, str) and raw in _SAFE_OAUTH_ERROR_CODES:
        return raw
    return None


_playback_rejection_auth: ContextVar[Callable[[str], None] | None] = ContextVar(
    "simkl_playback_rejection_auth", default=None
)


class SimklClient:
    """Asynchronous client for interacting with the Simkl API."""

    def __init__(
        self,
        config: type[Config] = Config,
        client: Optional[httpx.AsyncClient] = None,
        tokens_file: Optional[Path] = None,
        client_id: Optional[str] = None,
        client_secret: Optional[str] = None,
        *,
        settings: Any = None,
        crypto: Any = None,
        clock: Clock | None = None,
        transport_factory: TransportFactory | None = None,
    ) -> None:
        self._transport_factory = transport_factory
        self._clock = resolve_clock(clock)
        self.config = config
        self._settings = settings
        self._crypto = crypto
        try:
            stored_creds = self.settings.get_tracker_credentials("simkl", mask=False)
        except Exception:
            stored_creds = {}
        self.client_id = client_id or stored_creds.get("client_id") or config.SIMKL_CLIENT_ID
        self.client_secret = client_secret or stored_creds.get("client_secret") or config.SIMKL_CLIENT_SECRET
        self.base_url = config.SIMKL_API_URL.rstrip("/")
        self.tokens_file = tokens_file or config.SIMKL_TOKENS_FILE
        self._external_client = client is not None
        self._client: Optional[httpx.AsyncClient] = client
        self._delivery_observations: deque[dict[str, Any]] = deque(maxlen=24)
        self._playback_id_rejections: dict[bytes, float] = {}
        self._refresh_lock = asyncio.Lock()
        self._refresh_attempt = 0
        self._refresh_succeeded = False
        self._reauth_required: bool = False
        self._refresh_failure_reason: str | None = None
        self._refresh_failure_status: int | None = None
        self._refresh_blocked_for_token: str | None = None

        self.access_token: Optional[str] = None
        self.refresh_token: Optional[str] = None
        self.created_at: Optional[int] = None
        self.expires_in: Optional[int] = None
        self.user_name: Optional[str] = None
        self.account_generation = 0
        self.load_tokens()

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
            return str(self.settings.get_tracker_credentials("simkl", mask=False).get("client_id", ""))
        except Exception:
            return str(getattr(self.config, "SIMKL_CLIENT_ID", ""))

    @property
    def effective_client_secret(self) -> str:
        if self.client_secret:
            return self.client_secret
        try:
            return str(self.settings.get_tracker_credentials("simkl", mask=False).get("client_secret", ""))
        except Exception:
            return str(getattr(self.config, "SIMKL_CLIENT_SECRET", ""))

    def load_tokens(self) -> None:
        """Load stored access token, refresh token, and user info from disk."""
        if not self.tokens_file.exists():
            return
        try:
            data = self.crypto.read_secure_json(self.tokens_file)
            if data and isinstance(data, dict):
                self.account_generation += 1
                self.access_token = data.get("access_token")
                self.refresh_token = data.get("refresh_token")
                self.created_at = data.get("created_at")
                self.expires_in = data.get("expires_in")
                self.user_name = data.get("user_name") or data.get("user")
        except Exception as e:
            logger.error("Failed to load Simkl tokens from %s: %s", self.tokens_file, e)

    def _clear_reauth_state(self) -> None:
        self._reauth_required = False
        self._refresh_failure_reason = None
        self._refresh_failure_status = None
        self._refresh_blocked_for_token = None

    def save_tokens(self, token_data: dict[str, Any], *, refreshed: bool = False) -> None:
        """Atomically persist token data to disk."""
        try:
            self._clear_reauth_state()
            if not refreshed:
                self.account_generation += 1
            self.access_token = token_data.get("access_token")
            if "refresh_token" in token_data:
                self.refresh_token = token_data.get("refresh_token")
            if "created_at" in token_data:
                self.created_at = token_data.get("created_at")
            if "expires_in" in token_data:
                self.expires_in = token_data.get("expires_in")
            if "user_name" in token_data or "user" in token_data:
                self.user_name = token_data.get("user_name") or token_data.get("user")

            save_payload = {
                "access_token": self.access_token,
                "refresh_token": getattr(self, "refresh_token", None),
                "created_at": getattr(self, "created_at", None),
                "expires_in": getattr(self, "expires_in", None),
                "user_name": self.user_name,
                "user": self.user_name,
            }
            self.crypto.write_secure_json(self.tokens_file, save_payload)
            logger.info("Saved Simkl token for user: %s", self.user_name or "unknown")
        except Exception as e:
            logger.error("Failed to save Simkl tokens: %s", e)

    def delete_tokens(self) -> None:
        """Delete stored tokens from disk and memory."""
        self.account_generation += 1
        self._clear_reauth_state()
        self.access_token = None
        self.refresh_token = None
        self.created_at = None
        self.expires_in = None
        self.user_name = None
        if self.tokens_file.exists():
            try:
                self.tokens_file.unlink()
                logger.info("Deleted Simkl tokens file: %s", self.tokens_file)
            except Exception as e:
                logger.error("Failed to delete Simkl tokens file: %s", e)

    def get_access_token(self) -> Optional[str]:
        """Return the current access token if present."""
        return self.access_token

    def is_authenticated(self) -> bool:
        """Check if an access token is available."""
        return bool(self.access_token)

    def get_token_info(self) -> dict[str, Any]:
        """Return token health and normalized auth state for Simkl."""
        if not self.access_token:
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
        has_refresh = bool(self.refresh_token)
        has_expiry = bool(
            isinstance(self.created_at, (int, float))
            and isinstance(self.expires_in, (int, float))
            and self.created_at > 0
            and self.expires_in > 0
        )
        seconds_remaining = ((self.created_at or 0) + (self.expires_in or 0) - self._clock()) if has_expiry else None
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
                info["created_at"] = self.created_at
                info["expires_in"] = self.expires_in
            return info
        if not has_expiry:
            return {
                "status": "healthy",
                "healthy": True,
                "days_remaining": 30,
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
                "created_at": self.created_at,
                "expires_in": self.expires_in,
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
            "created_at": self.created_at,
            "expires_in": self.expires_in,
            "linked": True,
            "authenticated": True,
            "refreshable": has_refresh,
            "reauth_required": False,
            "auth_state": "refreshable" if (seconds_remaining <= 86400 and has_refresh) else "authenticated",
        }

    def is_enabled(self) -> bool:
        """Check if Simkl tracking is configured and enabled."""
        try:
            tracker_active = self.settings.is_tracker_enabled("simkl")
        except Exception:
            tracker_active = self.config.SIMKL_ENABLED
        return bool(self.effective_client_id) and tracker_active

    def _get_headers(self, auth: bool = True) -> dict[str, str]:
        """Construct HTTP headers required for Simkl API."""
        headers = {
            "Content-Type": "application/json",
            "simkl-api-key": self.effective_client_id,
        }
        if auth and self.access_token:
            headers["Authorization"] = f"Bearer {self.access_token}"
        return headers

    async def get_device_pin(self) -> dict[str, Any]:
        """Initiate OAuth Device PIN flow.

        Attempts modern OAuth 2.0 Device Flow (AUTH V2) first; falls back to
        legacy PIN flow (AUTH V1) if the client ID was registered on V1.

        Returns:
            dict containing user_code, device_code, verification_url, expires_in, interval.
        """
        cid = self.effective_client_id
        if not cid:
            return {"error": "SIMKL_CLIENT_ID not configured"}

        # 1. Try modern OAuth 2.0 Device Flow (AUTH V2)
        v2_url = f"{self.base_url}/oauth2/device"
        v2_data = {
            "client_id": cid,
            "scope": "media:read media:write",
        }
        try:
            resp = await self.get_client().post(
                v2_url,
                data=v2_data,
                headers={"Content-Type": "application/x-www-form-urlencoded", "User-Agent": "Omniscrobble/2.5"},
            )
            if resp.status_code == 200:
                data = resp.json()
                user_code = data.get("user_code", "")
                verification_url = data.get("verification_uri_complete") or data.get(
                    "verification_uri", "https://simkl.com/pin"
                )
                if verification_url == "https://simkl.com/pin" and user_code:
                    verification_url = f"https://simkl.com/pin?user_code={user_code}"
                return {
                    "auth_version": "v2",
                    "device_code": data.get("device_code"),
                    "user_code": user_code,
                    "verification_url": verification_url,
                    "expires_in": data.get("expires_in", 900),
                    "interval": data.get("interval", 5),
                }
            v2_status = resp.status_code
            logger.info("Simkl AUTH V2 device request returned %s; attempting legacy V1 fallback...", v2_status)
        except httpx.RequestError as e:
            logger.warning("Simkl AUTH V2 request failed (%s); trying V1...", e)

        # 2. Fall back to legacy AUTH V1 PIN flow
        v1_url = f"{self.base_url}/oauth/pin"
        params = {"client_id": cid}
        try:
            resp = await self.get_client().get(
                v1_url,
                params=params,
                headers={"Content-Type": "application/json", "User-Agent": "Omniscrobble/2.5"},
            )
            if resp.status_code == 200:
                data = resp.json()
                user_code = data.get("user_code", "")
                return {
                    "auth_version": "v1",
                    "device_code": "DEVICE_CODE",
                    "user_code": user_code,
                    "verification_url": data.get("verification_url", f"https://simkl.com/pin?code={user_code}"),
                    "expires_in": data.get("expires_in", 900),
                    "interval": data.get("interval", 5),
                }
            logger.warning("Simkl PIN request failed (%s): %s", resp.status_code, resp.text)
            detail = ""
            try:
                err_json = resp.json()
                detail = (
                    err_json.get("message") or err_json.get("error_description") or err_json.get("error") or resp.text
                )
            except Exception:
                detail = resp.text
            return {"error": f"Simkl API error: {resp.status_code}", "detail": detail}
        except httpx.RequestError as e:
            logger.error("Network error during Simkl PIN request: %s", e)
            return {"error": "Network error", "detail": str(e)}

    async def poll_device_pin(self, user_code: str, device_code: Optional[str] = None) -> dict[str, Any]:
        """Poll the status of an issued device PIN (supports AUTH V2 and legacy V1).

        Returns:
            dict with 'status': 'success' | 'pending' | 'error'
        """
        cid = self.effective_client_id
        if not cid:
            return {"status": "error", "error": "SIMKL_CLIENT_ID not configured"}
        generation = self.account_generation

        # AUTH V2 flow when real device_code is provided
        if device_code and device_code != "DEVICE_CODE":
            token_url = f"{self.base_url}/oauth2/token"
            data = {
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                "client_id": cid,
                "device_code": device_code,
            }
            c_secret = self.effective_client_secret
            if c_secret:
                data["client_secret"] = c_secret
            try:
                resp = await self.get_client().post(
                    token_url,
                    data=data,
                    headers={"Content-Type": "application/x-www-form-urlencoded", "User-Agent": "Omniscrobble/2.5"},
                )
                if resp.status_code == 200:
                    token_data = resp.json()
                    return await self._finish_device_login(
                        {
                            "access_token": token_data.get("access_token"),
                            "refresh_token": token_data.get("refresh_token"),
                            "created_at": int(self._clock()),
                            "expires_in": token_data.get("expires_in", 604800),
                        },
                        generation,
                    )
                elif resp.status_code == 400:
                    try:
                        err_json = resp.json()
                    except Exception:
                        err_json = {}
                    err = err_json.get("error", "")
                    logger.debug(
                        "Simkl OAuth device poll response (operation=oauth_device_poll, HTTP 400, error=%s).",
                        err if err in _SAFE_OAUTH_ERROR_CODES else "other",
                    )
                    if err in ("authorization_pending", "slow_down"):
                        return {"status": "pending", "message": err}
                    elif err == "expired_token":
                        return {
                            "status": "error",
                            "error": "Activation code expired",
                            "message": "The PIN has expired. Please generate a new code.",
                        }
                    return {
                        "status": "error",
                        "error": err or "Bad Request",
                        "detail": err_json.get("error_description", resp.text),
                    }
                elif resp.status_code == 401:
                    try:
                        err_json = resp.json()
                    except Exception:
                        err_json = {}
                    desc = err_json.get("error_description") or err_json.get("message") or ""
                    if not self.effective_client_secret:
                        err_msg = (
                            "Invalid client credentials. If your Simkl app was registered as "
                            "'Server apps & services', please configure your Client Secret in Settings Hub."
                        )
                    else:
                        err_msg = (
                            "Invalid client credentials. Please check your Simkl Client ID "
                            "and Client Secret in Settings Hub."
                        )
                    if desc and desc not in err_msg:
                        err_msg += f" ({desc})"
                    return {"status": "error", "error": err_msg, "detail": desc or resp.text}
                return {"status": "error", "error": f"HTTP {resp.status_code}", "detail": resp.text}
            except httpx.RequestError as e:
                return {"status": "error", "error": "Network error", "detail": str(e)}

        # Legacy AUTH V1 polling fallback
        url = f"{self.base_url}/oauth/pin/{user_code}"
        params = {"client_id": cid}
        try:
            resp = await self.get_client().get(
                url, params=params, headers={"Content-Type": "application/json", "User-Agent": "Omniscrobble/2.5"}
            )
            if resp.status_code == 200:
                data = resp.json()
                result = data.get("result")
                if result == "OK" and "access_token" in data:
                    return await self._finish_device_login(
                        {
                            "access_token": data["access_token"],
                            "refresh_token": None,
                            "created_at": None,
                            "expires_in": None,
                        },
                        generation,
                    )
                elif result == "KO" or data.get("message") == "authorization_pending":
                    return {"status": "pending", "message": "authorization_pending"}
                else:
                    return {"status": "pending", "message": data.get("message", "pending")}
            elif resp.status_code == 400:
                # 400 with authorization_pending is standard for Simkl PIN polling
                logger.debug("Simkl OAuth device poll response (operation=oauth_device_poll, HTTP 400, legacy_v1).")
                try:
                    data = resp.json()
                    if data.get("result") == "KO" or "pending" in data.get("message", "").lower():
                        return {"status": "pending", "message": data.get("message", "authorization_pending")}
                except Exception:
                    pass
                return {"status": "pending", "message": "authorization_pending"}
            return {"status": "error", "error": f"HTTP {resp.status_code}", "detail": resp.text}
        except httpx.RequestError as e:
            return {"status": "error", "error": "Network error", "detail": str(e)}

    async def _finish_device_login(self, tokens: dict[str, Any], generation: int) -> dict[str, Any]:
        access_token = tokens["access_token"]
        if not isinstance(access_token, str) or not access_token:
            return {"status": "error", "error": "Simkl did not return an access token"}
        if generation != self.account_generation:
            return {"status": "error", "error": "Simkl credentials changed during authorization"}
        headers = self._get_headers(auth=False)
        headers["Authorization"] = f"Bearer {access_token}"
        profile = await self._fetch_user_profile(headers)
        if generation != self.account_generation:
            return {"status": "error", "error": "Simkl credentials changed during authorization"}
        user = profile.get("user")
        tokens["user_name"] = user.get("name") if isinstance(user, dict) else None
        self.save_tokens(tokens)
        return {"status": "success", "result": "OK", "access_token": access_token, "user_name": self.user_name}

    async def refresh_access_token(self) -> bool:
        """Refresh AUTH V2 credentials once for overlapping callers."""
        generation, attempt = self.account_generation, self._refresh_attempt
        async with self._refresh_lock:
            if generation != self.account_generation:
                return False
            if attempt == self._refresh_attempt:
                succeeded = await self._exchange_refresh_token(generation)
                if generation != self.account_generation:
                    return False
                self._refresh_succeeded = succeeded
                self._refresh_attempt += 1
            return self._refresh_succeeded

    async def _refresh_after_rejection(self, generation: int, attempt: int) -> bool:
        """Reuse a refresh that completed while the rejected request was in flight."""
        if generation != self.account_generation:
            return False
        if attempt != self._refresh_attempt:
            return self._refresh_succeeded
        return bool(self.refresh_token and await self.refresh_access_token() and generation == self.account_generation)

    async def _exchange_refresh_token(self, generation: int) -> bool:
        if not self.refresh_token:
            return False
        if self._reauth_required and self._refresh_blocked_for_token == self.refresh_token:
            logger.info(
                "Skipping Simkl token refresh (operation=oauth_token_refresh); "
                "credentials were permanently rejected and require reauthorization."
            )
            return False
        cid = self.effective_client_id
        if not cid:
            return False

        token_url = f"{self.base_url}/oauth2/token"
        data = {
            "grant_type": "refresh_token",
            "client_id": cid,
            "refresh_token": self.refresh_token,
        }
        c_secret = self.effective_client_secret
        if c_secret:
            data["client_secret"] = c_secret
        try:
            resp = await self.get_client().post(
                token_url,
                data=data,
                headers={"Content-Type": "application/x-www-form-urlencoded", "User-Agent": "Omniscrobble/2.5"},
            )
            if resp.status_code == 200:
                if generation != self.account_generation:
                    return False
                token_data = resp.json()
                access_token = token_data.get("access_token") if isinstance(token_data, dict) else None
                if not isinstance(access_token, str) or not access_token:
                    logger.warning("Simkl token refresh response did not include an access token")
                    return False
                self._clear_reauth_state()
                self.save_tokens(
                    {
                        "access_token": access_token,
                        "refresh_token": token_data.get("refresh_token") or self.refresh_token,
                        "created_at": int(self._clock()),
                        "expires_in": token_data.get("expires_in", 604800),
                        "user_name": self.user_name,
                    },
                    refreshed=True,
                )
                logger.info("Successfully refreshed Simkl access token")
                return True
            if resp.status_code in (400, 401):
                err_code = _safe_oauth_error_code(resp)
                self._reauth_required = True
                self._refresh_failure_status = resp.status_code
                self._refresh_failure_reason = err_code or f"http_{resp.status_code}"
                self._refresh_blocked_for_token = str(self.refresh_token)
                logger.warning(
                    "Simkl OAuth token refresh permanently rejected "
                    "(operation=oauth_token_refresh, HTTP %s, error=%s); reauthorization required.",
                    resp.status_code,
                    self._refresh_failure_reason,
                )
                return False
            logger.warning(
                "Simkl OAuth token refresh failed transiently (operation=oauth_token_refresh, HTTP %s).",
                resp.status_code,
            )
            return False
        except (httpx.RequestError, ValueError) as e:
            logger.error("Error during Simkl oauth_token_refresh (%s)", type(e).__name__)
            return False

    async def get_user_profile(self) -> dict[str, Any]:
        """Fetch authenticated user profile settings."""
        if not self.is_authenticated():
            raise RuntimeError("Simkl authentication is required to read library snapshots.")
        return await self._fetch_user_profile(self._get_headers(auth=True))

    async def _fetch_user_profile(self, headers: dict[str, str]) -> dict[str, Any]:
        url = f"{self.base_url}/users/settings"
        try:
            resp = await self.get_client().get(url, headers=headers)
            if resp.status_code == 200:
                profile: dict[str, Any] = resp.json()
                return profile
            return {"error": f"HTTP {resp.status_code}", "detail": resp.text}
        except httpx.RequestError as e:
            return {"error": str(e)}

    async def check_connection(self) -> dict[str, Any]:
        """Check live connection status and token validity."""
        configured = bool(self.effective_client_id)
        if not configured:
            return {
                "configured": False,
                "enabled": False,
                "authenticated": False,
                "user": None,
                "status": "unconfigured",
            }

        if not self.is_authenticated():
            return {
                "configured": True,
                "enabled": self.is_enabled(),
                "authenticated": False,
                "user": None,
                "status": "not_authenticated",
            }

        profile = await self.get_user_profile()
        if "error" not in profile:
            user_data = profile.get("user", {})
            name = user_data.get("name") if isinstance(user_data, dict) else self.user_name
            if name:
                self.user_name = name
            return {
                "configured": True,
                "enabled": self.config.SIMKL_ENABLED,
                "authenticated": True,
                "user": self.user_name or name,
                "status": "connected",
            }
        return {
            "configured": True,
            "enabled": self.config.SIMKL_ENABLED,
            "authenticated": False,
            "user": self.user_name,
            "status": "expired",
            "error": profile.get("error"),
        }

    @staticmethod
    def _extract_media_ids(media: ParsedMedia) -> dict[str, Any]:
        ids: dict[str, Any] = {}
        if getattr(media, "ids", None):
            for k, v in media.ids.items():
                if v is not None and str(v).strip():
                    ids[str(k).lower()] = v
        if getattr(media, "imdb_id", None) and "imdb" not in ids:
            ids["imdb"] = str(media.imdb_id)
        if getattr(media, "tmdb_id", None) and "tmdb" not in ids:
            ids["tmdb"] = str(media.tmdb_id)
        if getattr(media, "tvdb_id", None) and "tvdb" not in ids:
            ids["tvdb"] = str(media.tvdb_id)
        return ids

    @staticmethod
    def _normalize_simkl_ids(raw_ids: Mapping[str, Any]) -> dict[str, Any]:
        normalized: dict[str, Any] = {}
        for k, v in raw_ids.items():
            if v is None or str(v).strip() == "":
                continue
            key = str(k).lower().strip()
            if key in {"simkl", "simkl_id"}:
                try:
                    normalized[key] = int(v)
                except (TypeError, ValueError):
                    normalized[key] = str(v)
            else:
                normalized[key] = str(v)
        return normalized

    def _resolve_show_meta(self, media: ParsedMedia) -> tuple[str, int | None, dict[str, Any]]:
        raw_show_title = getattr(media, "show_title", None) or getattr(media, "grandparent_title", None) or media.title
        explicit_show_year = getattr(media, "show_year", None)
        raw_show_year = (
            explicit_show_year
            if getattr(media, "media_type", None) == "episode"
            else (explicit_show_year or getattr(media, "year", None))
        )
        show_title, show_year = split_release_year(raw_show_title or "", raw_show_year)
        explicit_show_ids = getattr(media, "show_ids", None)
        ids_scope = getattr(media, "ids_scope", "auto")
        if isinstance(explicit_show_ids, Mapping) and explicit_show_ids:
            show_ids = self._normalize_simkl_ids(explicit_show_ids)
        elif ids_scope != "episode":
            show_ids = self._normalize_simkl_ids(self._extract_media_ids(media))
        else:
            # Never populate show.ids with episode-level identifiers.
            show_ids = {}
        return show_title or raw_show_title or "", show_year, show_ids

    def build_media_payload(self, media: ParsedMedia, progress: Optional[float] = None) -> dict[str, Any]:
        """Convert a ParsedMedia object into a Simkl-compliant scrobble payload."""
        raw_ids = self._extract_media_ids(media)
        payload: dict[str, Any] = {}
        if media.media_type == "movie":
            movie_data: dict[str, Any] = {
                "title": media.title,
                "ids": self._normalize_simkl_ids(raw_ids),
            }
            if media.year:
                movie_data["year"] = media.year
            payload["movie"] = movie_data
        else:
            show_title, show_year, show_ids = self._resolve_show_meta(media)
            show_data: dict[str, Any] = {
                "title": show_title,
            }
            if show_ids:
                show_data["ids"] = show_ids
            if show_year:
                show_data["year"] = show_year

            episode_data: dict[str, Any] = {}
            season_num = getattr(media, "season", None)
            if season_num is None:
                season_num = getattr(media, "parent_index", None)
            ep_num = getattr(media, "episode", None)
            if ep_num is None:
                ep_num = getattr(media, "index", None)

            if season_num is not None:
                episode_data["season"] = season_num
            if ep_num is not None:
                episode_data["number"] = ep_num
            if season_num is None and ep_num is None and getattr(media, "ids_scope", "auto") == "episode":
                ep_ids = {
                    k: v for k, v in self._normalize_simkl_ids(raw_ids).items() if k in {"tvdb", "anidb", "simkl"}
                }
                if ep_ids:
                    episode_data["ids"] = ep_ids
            if media.title and show_title and media.title != show_title:
                episode_data["title"] = media.title

            payload["show"] = show_data
            payload["episode"] = episode_data

        if progress is not None:
            payload["progress"] = max(0.0, min(100.0, round(float(progress), 1)))

        return payload

    async def scrobble_start(self, media: ParsedMedia, progress: float = 0.0) -> dict[str, Any]:
        """Send a playback start event to Simkl."""
        if not self.is_authenticated():
            return {"status": "skipped", "reason": "not_authenticated"}
        payload = self.build_media_payload(media, progress=progress)
        # Starting a title can finalize the previous open playback. Use
        # Simkl's highest supported minimum when the previous item is unknown.
        return await self._post_playback("/scrobble/start?min_progress=100", media, payload)

    async def scrobble_pause(self, media: ParsedMedia, progress: float = 0.0) -> dict[str, Any]:
        """Send a playback pause event to Simkl."""
        if not self.is_authenticated():
            return {"status": "skipped", "reason": "not_authenticated"}
        payload = self.build_media_payload(media, progress=progress)
        return await self._post_playback("/scrobble/pause", media, payload)

    async def _post_playback(self, endpoint: str, media: ParsedMedia, payload: dict[str, Any]) -> dict[str, Any]:
        if denied := blocked_media_send():
            return denied

        session_scope = (
            media._plex_viewing_generation
            or f"{media.server_type}:{media.username}:{media.rating_key or ''}:{media.media_type}"
        )
        identity_payload = {k: v for k, v in payload.items() if k != "progress"}

        def fingerprint(authorization: str) -> bytes:
            data = json.dumps((session_scope, authorization, identity_payload), sort_keys=True).encode()
            return hashlib.sha256(data).digest()

        key = fingerprint(self._get_headers(auth=True).get("Authorization", ""))
        rejected_at = self._playback_id_rejections.get(key)
        if rejected_at is not None and 0 <= self._clock() - rejected_at < _PLAYBACK_ID_REJECTION_TTL_SECONDS:
            return {"status": "skipped", "reason": "Simkl already rejected this playback request (id_err)."}
        self._playback_id_rejections.pop(key, None)
        rejected_key = key

        def record_authorization(authorization: str) -> None:
            nonlocal rejected_key
            rejected_key = fingerprint(authorization)

        token = _playback_rejection_auth.set(record_authorization)
        try:
            result = await self._post(endpoint, payload)
        finally:
            _playback_rejection_auth.reset(token)
        if result.get("code") == 404 and result.get("reason") == "id_err":
            self._playback_id_rejections[rejected_key] = self._clock()
            if len(self._playback_id_rejections) > _MAX_PLAYBACK_ID_REJECTIONS:
                self._playback_id_rejections.pop(next(iter(self._playback_id_rejections)))
        elif result.get("status") == "success":
            self._playback_id_rejections.pop(rejected_key, None)
        return result

    async def scrobble_stop(
        self, media: ParsedMedia, progress: float = 100.0, *, min_progress: int | None = None
    ) -> dict[str, Any]:
        """Send a playback stop / finish scrobble event to Simkl."""
        if not self.is_authenticated():
            return {"status": "skipped", "reason": "not_authenticated"}
        payload = self.build_media_payload(media, progress=progress)
        endpoint = "/scrobble/stop"
        if min_progress is not None:
            endpoint = f"{endpoint}?min_progress={min_progress}"
        return await self._post(endpoint, payload)

    async def sync_history(self, media: ParsedMedia, watched_at: Optional[str] = None) -> dict[str, Any]:
        """Sync a completed watched media item directly to Simkl history, preserving rewatch fidelity."""
        if not self.is_authenticated():
            return {"status": "skipped", "reason": "not_authenticated"}

        timestamp = watched_at or datetime.fromtimestamp(self._clock(), timezone.utc).isoformat()
        raw_ids = self._extract_media_ids(media)

        if media.media_type == "movie":
            item: dict[str, Any] = {
                "title": media.title,
                "ids": self._normalize_simkl_ids(raw_ids),
                "watched_at": timestamp,
            }
            if media.year:
                item["year"] = media.year
            payload = {"movies": [item]}
        else:
            show_title, show_year, show_ids = self._resolve_show_meta(media)
            ep_num = getattr(media, "episode", None)
            if ep_num is None:
                ep_num = getattr(media, "index", None) or 1
            season_num = getattr(media, "season", None)
            if season_num is None:
                season_num = getattr(media, "parent_index", None) or 1

            ep_item = {"number": ep_num, "watched_at": timestamp}
            season_item = {"number": season_num, "episodes": [ep_item]}
            show_item: dict[str, Any] = {"title": show_title, "seasons": [season_item]}
            if show_ids:
                show_item["ids"] = show_ids
            if show_year:
                show_item["year"] = show_year
            payload = {"shows": [show_item]}

        obs_ref: list[dict[str, Any]] = []
        raw_result = await self._post("/sync/history", payload, observation_out=obs_ref)
        verified = simkl_history_result(raw_result)
        if obs_ref:
            obs = obs_ref[0]
            if "item_confirmed" in verified:
                obs["item_confirmed"] = verified["item_confirmed"]
            if verified.get("status") == "error" and verified.get("reason") == "not_found":
                obs["state"] = "rejected"
                obs["reason"] = "not_found"
        return verified

    async def sync_ratings(self, media: ParsedMedia, rating: int) -> dict[str, Any]:
        """Sync a user rating (1-10) to Simkl."""
        if not self.is_authenticated():
            return {"status": "skipped", "reason": "not_authenticated"}

        raw_ids = self._extract_media_ids(media)
        score = max(1, min(10, int(round(rating))))
        if media.media_type == "movie":
            item: dict[str, Any] = {
                "title": media.title,
                "ids": self._normalize_simkl_ids(raw_ids),
                "rating": score,
            }
            if media.year:
                item["year"] = media.year
            payload = {"movies": [item]}
        else:
            show_title, show_year, show_ids = self._resolve_show_meta(media)
            item = {"title": show_title, "rating": score}
            if show_ids:
                item["ids"] = show_ids
            if show_year:
                item["year"] = show_year
            payload = {"shows": [item]}

        return await self._post("/sync/ratings", payload)

    async def get_all_items(self, media_type: str = "movies", date_from: Optional[str] = None) -> dict[str, Any]:
        """Fetch user's library items (completed, watching, plan_to_watch).

        Args:
            media_type: 'movies', 'shows', or 'anime'
            date_from: Optional ISO timestamp or date for incremental changes
        """
        if not self.is_authenticated():
            return {"error": "Not authenticated"}

        endpoint = f"/sync/all-items/{media_type}"
        params: dict[str, Any] = {"extended": "full"}
        if date_from:
            params["date_from"] = date_from

        res = await self._get(endpoint, params=params)
        if not isinstance(res, dict) or res.get("error") or res.get("code"):
            raise RuntimeError("Could not read the complete library snapshot from Simkl.")
        expected_key = media_type if media_type in {"movies", "shows", "anime"} else None
        if expected_key is None:
            raise ValueError("Unsupported Simkl library snapshot type.")
        allowed_keys = {expected_key, "completed", "watching", "hold", "dropped", "plantowatch", "plan_to_watch"}
        if any(key in res and not isinstance(res[key], list) for key in allowed_keys):
            raise RuntimeError("Simkl library snapshot returned an invalid item collection.")
        if not any(key in res for key in allowed_keys):
            raise RuntimeError("Simkl library snapshot did not contain a recognized collection.")
        return res

    async def get_watchlist(self, media_type: str = "movies") -> list[dict[str, Any]]:
        """Fetch Simkl Plan-to-Watch items for movies, shows, or anime."""
        type_key = media_type.lower() if media_type.lower() in ("movies", "shows", "anime") else "movies"
        data = await self.get_all_items(type_key)
        if not isinstance(data, dict):
            return []
        raw_items = data.get(type_key)
        if not isinstance(raw_items, list):
            return []
        return [
            item
            for item in raw_items
            if isinstance(item, dict)
            and str(item.get("status") or "").strip().lower() in {"plantowatch", "plan_to_watch"}
        ]

    async def get_activities(self) -> dict[str, Any]:
        """Fetch last activity timestamps for user's library."""
        if not self.is_authenticated():
            return {"error": "Not authenticated"}
        res = await self._get("/sync/activities")
        return res if isinstance(res, dict) else {}

    async def bulk_sync_history(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Bulk add movies/shows/episodes to Simkl watched history."""
        if not self.is_authenticated():
            return {"status": "skipped", "reason": "not_authenticated"}
        return await self._post("/sync/history", payload)

    async def remove_history(self, payload: dict[str, Any]) -> dict[str, Any]:
        """POST /sync/history/remove - Remove movies/shows/episodes from Simkl watched history."""
        if not self.is_authenticated():
            return {"status": "skipped", "reason": "not_authenticated"}
        return await self._post("/sync/history/remove", payload)

    async def bulk_sync_ratings(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Bulk add movie/show ratings to Simkl."""
        if not self.is_authenticated():
            return {"status": "skipped", "reason": "not_authenticated"}
        return await self._post("/sync/ratings", payload)

    async def _get(self, endpoint: str, params: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        """Internal helper to execute authorized GET requests."""
        url = f"{self.base_url}{endpoint}"
        headers = self._get_headers(auth=True)
        generation, attempt = self.account_generation, self._refresh_attempt
        try:
            resp = await self.get_client().get(url, params=params, headers=headers)
            if resp.status_code == 200:
                try:
                    data: dict[str, Any] = resp.json()
                    return data
                except Exception:
                    return {}
            elif resp.status_code == 401:
                logger.warning("Simkl authentication rejected (401 Unauthorized)")
                if await self._refresh_after_rejection(generation, attempt):
                    retry_headers = self._get_headers(auth=True)
                    retry_resp = await self.get_client().get(url, params=params, headers=retry_headers)
                    if retry_resp.status_code == 200:
                        try:
                            retry_data: dict[str, Any] = retry_resp.json()
                            return retry_data
                        except Exception:
                            return {}
                return {"error": "unauthorized", "code": 401}
            elif resp.status_code == 429:
                logger.warning("Simkl rate limit reached (429 Too Many Requests)")
                return {"error": "rate_limited", "code": 429}
            else:
                operation = (
                    "library_snapshot_read"
                    if endpoint.startswith("/sync/all-items/")
                    else "activities_read"
                    if endpoint == "/sync/activities"
                    else "api_read"
                )
                logger.warning("Simkl API error (%s) for %s: http_rejection", resp.status_code, operation)
                return {"error": f"HTTP {resp.status_code}", "code": resp.status_code, "detail": resp.text}
        except httpx.RequestError as e:
            logger.error("Network error communicating with Simkl on %s: %s", endpoint, e)
            return {"error": "network_error", "detail": str(e)}

    def get_delivery_observations(self) -> list[dict[str, Any]]:
        return [entry.copy() for entry in self._delivery_observations]

    def _observe_delivery(
        self,
        operation: str,
        started_at: str,
        response: httpx.Response | None,
        *,
        observation_out: list[dict[str, Any]] | None = None,
    ) -> str | None:
        code = response.status_code if response is not None else None
        reason = None
        if code in (200, 201):
            state = "http_2xx"
        elif code == 429:
            state, reason = "rejected", "rate_limited"
        elif code is not None and 400 <= code < 500 and code != 408:
            state, reason = "rejected", "http_rejection"
            if code == 404 and response is not None:
                try:
                    body = response.json()
                except ValueError:
                    body = response.text.strip()
                if body == "id_err" or (isinstance(body, dict) and body.get("error") == "id_err"):
                    reason = "id_err"
        else:
            state, reason = "unconfirmed", "transport_error" if code is None else "http_error"
        observation = {
            "operation": operation,
            "started_at": started_at,
            "observed_at": datetime.fromtimestamp(self._clock(), timezone.utc).isoformat(),
            "state": state,
            "reason": reason,
            "http_status": code,
        }
        self._delivery_observations.append(observation)
        if observation_out is not None:
            observation_out.append(observation)
        return reason

    async def _post(
        self,
        endpoint: str,
        payload: dict[str, Any],
        *,
        observation_out: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Internal helper to execute authorized POST requests."""
        url = f"{self.base_url}{endpoint}"
        headers = self._get_headers(auth=True)
        generation, attempt = self.account_generation, self._refresh_attempt
        denied = blocked_media_send()
        if denied:
            return denied
        operation = _DELIVERY_OPERATIONS.get(endpoint.partition("?")[0])
        started_at = datetime.fromtimestamp(self._clock(), timezone.utc).isoformat() if operation else None
        try:
            resp = await self.get_client().post(url, json=payload, headers=headers)
            if resp.status_code == 401:
                logger.warning("Simkl authentication rejected (401 Unauthorized)")
                if await self._refresh_after_rejection(generation, attempt):
                    headers = self._get_headers(auth=True)
                    denied = blocked_media_send()
                    if denied:
                        return {
                            "status": "error",
                            "error": "unauthorized",
                            "code": 401,
                            "retry_blocked": denied["reason"],
                        }
                    resp = await self.get_client().post(url, json=payload, headers=headers)
            reason = (
                self._observe_delivery(operation, started_at, resp, observation_out=observation_out)
                if operation and started_at
                else None
            )
            if resp.status_code in (200, 201):
                try:
                    return {"status": "success", "data": resp.json()}
                except Exception:
                    return {"status": "success", "data": resp.text}
            if resp.status_code == 401:
                return {"status": "error", "error": "unauthorized", "code": 401}
            if resp.status_code == 429:
                logger.warning("Simkl rate limit reached (429 Too Many Requests)")
                return {"status": "error", "error": "rate_limited", "code": 429}
            if operation:
                logger.warning("Simkl API error (%s) for %s: %s", resp.status_code, operation, reason)
            else:
                logger.warning("Simkl API error (%s) for api_post: http_rejection", resp.status_code)
            error = {"status": "error", "code": resp.status_code, "detail": resp.text}
            if reason == "id_err":
                error["reason"] = reason
                if record_authorization := _playback_rejection_auth.get():
                    record_authorization(headers.get("Authorization", ""))
            return error
        except httpx.RequestError as e:
            if operation and started_at:
                self._observe_delivery(operation, started_at, None)
                logger.error("Network error communicating with Simkl for %s", operation)
            else:
                logger.error("Network error communicating with Simkl on %s: %s", endpoint, e)
            return {"status": "error", "error": "network_error", "detail": str(e)}

    def get_client(self) -> httpx.AsyncClient:
        """Create the owned HTTP session only when an operation needs it."""
        if self._client is None or self._client.is_closed:
            self._client = create_http_client(timeout=15.0, transport_factory=self._transport_factory)
            self._external_client = False
        return self._client

    async def close(self) -> None:
        """Close the underlying HTTP client if owned."""
        if not self._external_client and self._client is not None and not self._client.is_closed:
            await self._client.aclose()
