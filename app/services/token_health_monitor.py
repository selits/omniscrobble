"""Proactive token expiration monitor and health alert service for Omniscrobble.

Periodically evaluates OAuth token validity across Trakt, Simkl, MyAnimeList,
and partner co-watch accounts. Proactively attempts automatic token refresh within
24 hours of expiration, and dispatches push alerts with re-authorization links
when manual intervention is required.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from functools import lru_cache
from typing import Any, Optional

from app.config import Config
from app.services.url_resolver import ExternalUrlResolver
from app.services.user_manager import is_valid_named_profile

logger = logging.getLogger("omniscrobble.token_monitor")

EXPIRATION_ALERT_THRESHOLD_SECONDS = 86400  # 24 hours


class TokenHealthMonitor:
    """Evaluates OAuth token lifespans and dispatches proactive health alerts."""

    def __init__(
        self,
        config: type[Config] = Config,
        *,
        notifications: Any = None,
        clock: Callable[[], float] | None = None,
        settings: Any = None,
    ) -> None:
        self.config = config
        if notifications is None:
            from app.services.notifier import notifier

            notifications = notifier
        self.notifications = notifications
        self.clock = clock or (lambda: time.time())
        self.url_resolver = ExternalUrlResolver(config, settings)

    def _reauth_url(self, route: str, *, user: str | None = None) -> str | None:
        """Build a notification action only from a validated external base URL."""
        return self.url_resolver.build(route, query={"user": user} if user is not None else None)

    def _expiration_threshold_seconds(self) -> int:
        """Return the validated runtime warning window, defaulting to 24 hours."""
        try:
            settings: Any = self.url_resolver.settings
            if settings is None:
                return EXPIRATION_ALERT_THRESHOLD_SECONDS
            value = settings.get_notifications(mask=False).get("token_expiry_warning_hours", 24)
            hours = int(value)
            return hours * 3600 if hours in (24, 48, 72) else EXPIRATION_ALERT_THRESHOLD_SECONDS
        except (AttributeError, TypeError, ValueError):
            return EXPIRATION_ALERT_THRESHOLD_SECONDS

    async def evaluate_trakt(self, trakt_client: Any) -> dict[str, Any]:
        """Evaluate primary Trakt account token health."""
        if not trakt_client.is_authenticated():
            return {
                "service": "Trakt.tv",
                "configured": bool(trakt_client.client_id),
                "authenticated": False,
                "status": "not_authenticated",
                "auth_state": "unlinked",
                "refreshable": False,
                "days_remaining": 0,
                "needs_reauth": True,
                "reauth_url": self._reauth_url("/auth"),
            }

        tokens = trakt_client.load_tokens() or {}
        if not isinstance(tokens, dict):
            tokens = {}
        has_refresh = bool(tokens.get("refresh_token"))
        reauth_required = getattr(trakt_client, "_reauth_required", False) is True
        created_at = tokens.get("created_at", 0)
        expires_in = tokens.get("expires_in", 0)
        now = self.clock()
        has_expiry = bool(created_at and expires_in)
        seconds_remaining = (
            ((created_at + expires_in) - now)
            if isinstance(created_at, (int, float)) and isinstance(expires_in, (int, float)) and has_expiry
            else 0
        )
        days_remaining = max(0, int(seconds_remaining // 86400)) if has_expiry else 0

        if reauth_required:
            return {
                "service": "Trakt.tv",
                "configured": True,
                "authenticated": True,
                "status": "reauth_required",
                "auth_state": "reauth_required",
                "refreshable": False,
                "days_remaining": days_remaining,
                "seconds_remaining": max(0, int(seconds_remaining)) if has_expiry else 0,
                "needs_reauth": True,
                "reauth_url": self._reauth_url("/auth"),
            }

        if not has_expiry:
            return {
                "service": "Trakt.tv",
                "configured": True,
                "authenticated": True,
                "status": "healthy",
                "auth_state": "authenticated",
                "refreshable": has_refresh,
                "days_remaining": 90,
                "needs_reauth": False,
                "reauth_url": self._reauth_url("/auth"),
            }

        if seconds_remaining <= self._expiration_threshold_seconds():
            # Proactively attempt renewal
            logger.info(
                "Trakt token within warning window of expiry (seconds: %d); attempting refresh...", seconds_remaining
            )
            try:
                refreshed = await trakt_client.refresh_token()
                if refreshed and refreshed.get("access_token"):
                    logger.info("Successfully refreshed Trakt access token proactively.")
                    return {
                        "service": "Trakt.tv",
                        "configured": True,
                        "authenticated": True,
                        "status": "healthy",
                        "auth_state": "authenticated",
                        "refreshable": bool(refreshed.get("refresh_token") or has_refresh),
                        "days_remaining": 90,
                        "needs_reauth": False,
                        "reauth_url": self._reauth_url("/auth"),
                    }
            except Exception as e:
                logger.error("Proactive Trakt refresh failed: %s", e)

            if getattr(trakt_client, "_reauth_required", False) is True:
                return {
                    "service": "Trakt.tv",
                    "configured": True,
                    "authenticated": True,
                    "status": "reauth_required",
                    "auth_state": "reauth_required",
                    "refreshable": False,
                    "days_remaining": days_remaining,
                    "seconds_remaining": max(0, int(seconds_remaining)),
                    "needs_reauth": True,
                    "reauth_url": self._reauth_url("/auth"),
                }

            # If still near expiry or expired after refresh attempt
            status = "expired" if seconds_remaining <= 0 else "near_expiry"
            auth_state = "expired" if seconds_remaining <= 0 else ("refreshable" if has_refresh else "authenticated")
            return {
                "service": "Trakt.tv",
                "configured": True,
                "authenticated": True,
                "status": status,
                "auth_state": auth_state,
                "refreshable": has_refresh,
                "days_remaining": days_remaining,
                "seconds_remaining": max(0, int(seconds_remaining)),
                "needs_reauth": True,
                "reauth_url": self._reauth_url("/auth"),
            }

        return {
            "service": "Trakt.tv",
            "configured": True,
            "authenticated": True,
            "status": "healthy",
            "auth_state": "refreshable" if (seconds_remaining <= 86400 and has_refresh) else "authenticated",
            "refreshable": has_refresh,
            "days_remaining": days_remaining,
            "seconds_remaining": int(seconds_remaining),
            "needs_reauth": False,
            "reauth_url": self._reauth_url("/auth"),
        }

    async def evaluate_simkl(self, simkl_client: Any) -> dict[str, Any]:
        """Evaluate Simkl account token health."""
        if not simkl_client.is_authenticated():
            return {
                "service": "Simkl",
                "configured": bool(simkl_client.effective_client_id),
                "authenticated": False,
                "status": "not_authenticated",
                "auth_state": "unlinked",
                "refreshable": False,
                "days_remaining": 0,
                "needs_reauth": True,
                "reauth_url": self._reauth_url("/auth/simkl"),
            }

        raw_refresh = getattr(simkl_client, "refresh_token", None)
        has_refresh = isinstance(raw_refresh, str) and bool(raw_refresh)
        reauth_required = getattr(simkl_client, "_reauth_required", False) is True
        created_at = getattr(simkl_client, "created_at", None)
        expires_in = getattr(simkl_client, "expires_in", None)
        now = self.clock()
        has_expiry = bool(
            isinstance(created_at, (int, float))
            and isinstance(expires_in, (int, float))
            and created_at > 0
            and expires_in > 0
        )
        seconds_remaining = (
            ((created_at + expires_in) - now)
            if isinstance(created_at, (int, float)) and isinstance(expires_in, (int, float)) and has_expiry
            else 0
        )
        days_remaining = max(0, int(seconds_remaining // 86400)) if has_expiry else 0

        if reauth_required:
            return {
                "service": "Simkl",
                "configured": True,
                "authenticated": True,
                "status": "reauth_required",
                "auth_state": "reauth_required",
                "refreshable": False,
                "days_remaining": days_remaining,
                "seconds_remaining": max(0, int(seconds_remaining)) if has_expiry else 0,
                "needs_reauth": True,
                "reauth_url": self._reauth_url("/auth/simkl"),
            }

        if not has_expiry:
            return {
                "service": "Simkl",
                "configured": True,
                "authenticated": True,
                "status": "healthy",
                "auth_state": "authenticated",
                "refreshable": has_refresh,
                "days_remaining": 30,
                "needs_reauth": False,
                "reauth_url": self._reauth_url("/auth/simkl"),
            }

        if seconds_remaining <= self._expiration_threshold_seconds():
            logger.info(
                "Simkl token within warning window of expiry (seconds: %d); attempting refresh...", seconds_remaining
            )
            try:
                success = await simkl_client.refresh_access_token()
                if success:
                    logger.info("Successfully refreshed Simkl access token proactively.")
                    seconds_remaining = (simkl_client.created_at + simkl_client.expires_in) - self.clock()
                    return {
                        "service": "Simkl",
                        "configured": True,
                        "authenticated": True,
                        "status": "healthy",
                        "auth_state": "authenticated",
                        "refreshable": isinstance(getattr(simkl_client, "refresh_token", None), str)
                        and bool(simkl_client.refresh_token),
                        "days_remaining": max(0, int(seconds_remaining // 86400)),
                        "needs_reauth": False,
                        "reauth_url": self._reauth_url("/auth/simkl"),
                    }
            except Exception as e:
                logger.error("Proactive Simkl refresh failed: %s", e)

            if getattr(simkl_client, "_reauth_required", False) is True:
                return {
                    "service": "Simkl",
                    "configured": True,
                    "authenticated": True,
                    "status": "reauth_required",
                    "auth_state": "reauth_required",
                    "refreshable": False,
                    "days_remaining": days_remaining,
                    "seconds_remaining": max(0, int(seconds_remaining)),
                    "needs_reauth": True,
                    "reauth_url": self._reauth_url("/auth/simkl"),
                }

            status = "expired" if seconds_remaining <= 0 else "near_expiry"
            auth_state = "expired" if seconds_remaining <= 0 else ("refreshable" if has_refresh else "authenticated")
            return {
                "service": "Simkl",
                "configured": True,
                "authenticated": True,
                "status": status,
                "auth_state": auth_state,
                "refreshable": has_refresh,
                "days_remaining": days_remaining,
                "seconds_remaining": max(0, int(seconds_remaining)),
                "needs_reauth": True,
                "reauth_url": self._reauth_url("/auth/simkl"),
            }

        return {
            "service": "Simkl",
            "configured": True,
            "authenticated": True,
            "status": "healthy",
            "auth_state": "refreshable" if (seconds_remaining <= 86400 and has_refresh) else "authenticated",
            "refreshable": has_refresh,
            "days_remaining": days_remaining,
            "seconds_remaining": int(seconds_remaining),
            "needs_reauth": False,
            "reauth_url": self._reauth_url("/auth/simkl"),
        }

    async def evaluate_mal(self, mal_client: Any) -> dict[str, Any]:
        """Evaluate MyAnimeList account token health."""
        if not mal_client.is_authenticated():
            return {
                "service": "MyAnimeList",
                "configured": bool(mal_client.effective_client_id),
                "authenticated": False,
                "status": "not_authenticated",
                "days_remaining": 0,
                "needs_reauth": True,
                "reauth_url": self._reauth_url("/auth/mal"),
            }

        return {
            "service": "MyAnimeList",
            "configured": True,
            "authenticated": True,
            "status": "healthy",
            "days_remaining": 30,
            "needs_reauth": False,
            "reauth_url": self._reauth_url("/auth/mal"),
        }

    async def run_check_cycle(
        self,
        trakt_client: Any,
        simkl_client: Optional[Any] = None,
        mal_client: Optional[Any] = None,
        user_mgr: Optional[Any] = None,
    ) -> dict[str, Any]:
        """Execute a full evaluation across all services and dispatch alerts if needed."""
        results: dict[str, Any] = {}

        # 1. Primary Trakt
        trakt_status = await self.evaluate_trakt(trakt_client)
        results["trakt"] = trakt_status
        if trakt_status.get("needs_reauth") and trakt_status.get("status") in (
            "near_expiry",
            "expired",
            "reauth_required",
        ):
            hours = max(1, trakt_status.get("seconds_remaining", 0) // 3600)
            msg = (
                f"Trakt.tv OAuth access token {trakt_status['status'].replace('_', ' ')} "
                f"(approx {hours}h remaining or auto-refresh failed)."
            )
            await self.notifications.send_token_expiry_alert("Trakt.tv", msg, trakt_status["reauth_url"])

        # 2. Simkl
        if simkl_client:
            simkl_status = await self.evaluate_simkl(simkl_client)
            results["simkl"] = simkl_status
            if simkl_status.get("needs_reauth") and simkl_status.get("status") in (
                "near_expiry",
                "expired",
                "reauth_required",
            ):
                hours = max(1, simkl_status.get("seconds_remaining", 0) // 3600)
                msg = (
                    f"Simkl OAuth access token {simkl_status['status'].replace('_', ' ')} "
                    f"(approx {hours}h remaining or auto-refresh failed)."
                )
                await self.notifications.send_token_expiry_alert("Simkl", msg, simkl_status["reauth_url"])

        # 3. MyAnimeList
        if mal_client:
            mal_status = await self.evaluate_mal(mal_client)
            results["mal"] = mal_status

        # 4. Named household profiles. Trakt and Simkl expose token expiry metadata
        # and refresh operations; MAL/AniList access tokens do not currently do so.
        if user_mgr:
            profiles = []
            list_profiles = getattr(user_mgr, "list_configured_users", None)
            if callable(list_profiles):
                profiles = [
                    str(profile.get("username", ""))
                    for profile in list_profiles()
                    if isinstance(profile, dict)
                    and not profile.get("is_default")
                    and is_valid_named_profile(profile.get("username"))
                ]
            else:
                partner_username = getattr(self.config, "CO_WATCH_USER", "").strip()
                if is_valid_named_profile(partner_username):
                    profiles = [partner_username]

            for username in dict.fromkeys(profiles):
                for tracker, evaluator, route in (
                    ("trakt", self.evaluate_trakt, "/auth"),
                    ("simkl", self.evaluate_simkl, "/auth/simkl"),
                ):
                    try:
                        client = user_mgr.get_tracker_client(username, tracker, allow_primary=False)
                    except (AttributeError, TypeError, ValueError):
                        if tracker == "trakt":
                            try:
                                client = user_mgr.get_client(username)
                            except (AttributeError, TypeError, ValueError):
                                continue
                        else:
                            continue
                    if not client.is_authenticated():
                        continue
                    status = await evaluator(client)
                    label = f"{tracker.title()} (@{username})"
                    status["service"] = label
                    status["reauth_url"] = self._reauth_url(route, user=username)
                    results[f"{tracker}_{username}"] = status
                    if status.get("needs_reauth") and status.get("status") in (
                        "near_expiry",
                        "expired",
                        "reauth_required",
                    ):
                        hours = max(1, status.get("seconds_remaining", 0) // 3600)
                        msg = f"{label} token {status['status'].replace('_', ' ')} (approx {hours}h remaining)."
                        await self.notifications.send_token_expiry_alert(label, msg, status["reauth_url"])

        return results


# Global singleton monitor
@lru_cache(maxsize=1)
def _legacy_default() -> TokenHealthMonitor:
    """Construct the compatibility default only when explicitly requested."""
    Config.ensure_environment()
    return TokenHealthMonitor()


def __getattr__(name: str) -> Any:
    if name == "token_health_mgr":
        return _legacy_default()
    raise AttributeError(name)
