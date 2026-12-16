"""Select notification routes and coordinate provider delivery."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from functools import lru_cache
from typing import Any, Optional, Protocol, TypeVar, cast

import httpx

from app.config import Config
from app.plex_parser import ParsedMedia
from app.services.eligibility import EligibilityDecision, is_viewing_observation, send_with_eligibility
from app.services.notification_delivery import (
    DISCORD_COLOR_COWATCH as DISCORD_COLOR_COWATCH,
)
from app.services.notification_delivery import (
    GOTIFY_PRIORITIES,
    PUSHOVER_PRIORITIES,
    NotificationDelivery,
)
from app.services.notification_delivery import (
    format_media_title as format_media_title,
)
from app.services.notification_delivery import (
    get_trakt_url as get_trakt_url,
)
from app.services.notification_preferences import NotificationCooldowns, NotificationPreferences
from app.transports import TransportFactory

logger = logging.getLogger("notifier")
_Result = TypeVar("_Result")


class NotificationSettingsSource(Protocol):
    def get_custom_notifications(self) -> Mapping[str, Any]: ...


class Notifier(NotificationDelivery):
    """Apply notification preferences and fan out to the six providers."""

    def __init__(
        self,
        config: type[Config] = Config,
        *,
        settings: NotificationSettingsSource | None = None,
        clock: Callable[[], float] | None = None,
        transport_factory: TransportFactory | None = None,
        viewing_guard: Callable[[ParsedMedia], EligibilityDecision] | None = None,
    ) -> None:
        self._settings = settings
        preferences = NotificationPreferences(config, self._get_overrides)
        super().__init__(config, preferences, clock or time.time, transport_factory)
        self._cooldowns = NotificationCooldowns()
        self._viewing_guard = viewing_guard

    async def _with_viewing_guard(self, media: ParsedMedia, delivery: Awaitable[_Result]) -> _Result:
        guard = self._viewing_guard
        if guard is None or not is_viewing_observation(media.event):
            return await delivery
        return await send_with_eligibility(lambda: guard(media), delivery)

    @property
    def settings(self) -> NotificationSettingsSource:
        if self._settings is not None:
            return self._settings
        from app.services.settings_manager import settings_mgr

        return cast(NotificationSettingsSource, settings_mgr)

    def _get_overrides(self) -> Mapping[str, Any]:
        return self.settings.get_custom_notifications()

    def _notification_route(self, event: str) -> tuple[set[str], str]:
        route = self._preferences.route(event)
        return set(route.destinations), route.severity

    def _profile_subscribed(self, event: str, username: str) -> bool:
        return self._preferences.route(event).includes_profile(username)

    async def send_operational_notification(
        self,
        event: str,
        title: str,
        message: str,
        severity: str = "normal",
        client: Optional[httpx.AsyncClient] = None,
    ) -> bool:
        """Send a system event using its saved route and severity."""
        route = self._preferences.route(event)
        return await self._deliver_operational_notification(route.destinations, route.severity, title, message, client)

    def _is_event_enabled(self, key: str, fallback_config_attr: str, default: bool = True) -> bool:
        return self._preferences.is_enabled(key, fallback_config_attr, default)

    def get_status(self) -> dict[str, Any]:
        """Returns the current activation state for configured notification channels."""
        return {
            "discord": bool(self._get_discord_url()),
            "telegram": bool(self._get_telegram_token() and self._get_telegram_chat_id()),
            "ntfy": bool(self._get_ntfy_url()),
            "pushover": bool(self._get_pushover_user_key() and self._get_pushover_api_token()),
            "gotify": bool(self._get_gotify_url() and self._get_gotify_token()),
            "matrix": bool(
                self._get_matrix_homeserver_url() and self._get_matrix_access_token() and self._get_matrix_room_id()
            ),
            "notify_on_scrobble": self._is_event_enabled("notify_on_scrobble", "NOTIFY_ON_SCROBBLE", True),
            "notify_on_rate": self._is_event_enabled("notify_on_rate", "NOTIFY_ON_RATE", True),
            "notify_on_collection": self._is_event_enabled("notify_on_collection", "NOTIFY_ON_COLLECTION", True),
            "notify_on_failure": self._is_event_enabled("notify_on_failure", "NOTIFY_ON_FAILURE", True),
            "weekly_digest_enabled": self._is_event_enabled("weekly_digest_enabled", "WEEKLY_DIGEST_ENABLED", False),
        }

    async def send_failure_alert(
        self,
        media: ParsedMedia,
        failed_tracker: str,
        error_msg: str,
        user: str = "",
        is_retryable: bool = False,
        client: Optional[httpx.AsyncClient] = None,
    ) -> bool:
        """Sends a failure alert notification with spam-prevention deduplication."""
        if not self._is_event_enabled("notify_on_failure", "NOTIFY_ON_FAILURE", True):
            return False
        if not self._profile_subscribed("failure", user):
            return False

        if not self._cooldowns.begin_failure(media.title or "Unknown", failed_tracker, str(error_msg), self._clock()):
            logger.debug("Suppressing duplicate failure alert")
            return False

        safe_title = (media.title or "Unknown")[:120]
        retry_note = " Retry is queued." if is_retryable else ""
        if failed_tracker == "Trakt collection" and "collection_limit_reached" in str(error_msg):
            message = (
                f"Trakt has reached its collection limit while adding {safe_title}. No retry was queued. "
                "Disable automatic collection adds in Settings Hub (or with SYNC_COLLECTION=false) "
                "or retry after Trakt permits them."
            )
        else:
            message = f"{failed_tracker} sync failed for {safe_title}.{retry_note}"
        return await self._with_viewing_guard(
            media,
            self.send_operational_notification(
                "failure",
                f"Sync failed: {safe_title}",
                message,
                severity="high",
                client=client,
            ),
        )

    async def dispatch(
        self,
        media: ParsedMedia,
        action: str,
        client: Optional[httpx.AsyncClient] = None,
        cowatch_partner: Optional[str] = None,
        trackers: Optional[list[str]] = None,
    ) -> None:
        """Dispatches notifications across all enabled channels concurrently."""
        if action == "playback_start":
            if not self._profile_subscribed("playback_start", media.username):
                return
            title = format_media_title(media)
            await self._with_viewing_guard(
                media,
                self.send_operational_notification(
                    "playback_start",
                    f"Playback started: {title}",
                    f"{media.username or 'A user'} started {title}.",
                    client=client,
                ),
            )
            return
        if action in ("mark_watched", "scrobble_stop"):
            if not self._is_event_enabled("notify_on_scrobble", "NOTIFY_ON_SCROBBLE", True):
                return
        elif action == "rate":
            if not self._is_event_enabled("notify_on_rate", "NOTIFY_ON_RATE", True):
                return
        elif action == "collection":
            if not self._is_event_enabled("notify_on_collection", "NOTIFY_ON_COLLECTION", True):
                return
        elif action == "arr_add":
            if not getattr(self.config, "ARR_NOTIFY_ON_ADD", True):
                return
        else:
            return

        event = "scrobble" if action in ("mark_watched", "scrobble_stop") else action
        route = self._preferences.route(event)
        if not route.includes_profile(media.username):
            return
        destinations, severity = route.destinations, route.severity
        priority = PUSHOVER_PRIORITIES[severity]

        tasks = []
        if "discord" in destinations and self._get_discord_url():
            tasks.append(
                self.send_discord(media, action, client=client, cowatch_partner=cowatch_partner, trackers=trackers)
            )
        if "telegram" in destinations and self._get_telegram_token() and self._get_telegram_chat_id():
            tasks.append(
                self.send_telegram(media, action, client=client, cowatch_partner=cowatch_partner, trackers=trackers)
            )
        if "ntfy" in destinations and self._get_ntfy_url():
            tasks.append(
                self.send_ntfy(
                    media, action, client=client, cowatch_partner=cowatch_partner, trackers=trackers, severity=severity
                )
            )
        if "pushover" in destinations and self._get_pushover_user_key() and self._get_pushover_api_token():
            tasks.append(
                self.send_pushover(
                    media,
                    action,
                    client=client,
                    cowatch_partner=cowatch_partner,
                    trackers=trackers,
                    priority_override=priority,
                )
            )
        gotify_priority = GOTIFY_PRIORITIES[severity]
        if "gotify" in destinations and self._get_gotify_url() and self._get_gotify_token():
            tasks.append(
                self.send_gotify(
                    media,
                    action,
                    client=client,
                    cowatch_partner=cowatch_partner,
                    trackers=trackers,
                    priority=gotify_priority,
                )
            )
        if (
            "matrix" in destinations
            and self._get_matrix_homeserver_url()
            and self._get_matrix_access_token()
            and self._get_matrix_room_id()
        ):
            tasks.append(
                self.send_matrix(media, action, client=client, cowatch_partner=cowatch_partner, trackers=trackers)
            )

        if tasks:

            async def deliver() -> None:
                await asyncio.gather(*tasks, return_exceptions=True)

            if event == "scrobble":
                await self._with_viewing_guard(media, deliver())
            else:
                await deliver()

    async def send_token_expiry_alert(
        self,
        service_name: str,
        message: str,
        reauth_url: str | None,
        client: Optional[httpx.AsyncClient] = None,
    ) -> bool:
        """Send a token warning at most once per day per service after delivery."""
        now = self._clock()
        if not self._cooldowns.begin_token(service_name, now):
            return False
        delivered = False
        try:
            route = self._preferences.route("token_expiry")
            delivered = await self._deliver_token_expiry_alert(
                route.destinations,
                route.severity,
                service_name,
                message,
                reauth_url,
                client,
            )
        finally:
            self._cooldowns.finish_token(service_name, now if delivered else None)
        if delivered:
            logger.info("Dispatched token expiration alert for %s", service_name)
        return delivered


@lru_cache(maxsize=1)
def _legacy_default() -> Notifier:
    """Construct the compatibility default only when explicitly requested."""
    Config.ensure_environment()
    return Notifier()


def __getattr__(name: str) -> Notifier:
    if name == "notifier":
        return _legacy_default()
    raise AttributeError(name)
