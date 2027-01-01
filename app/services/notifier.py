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
from app.services.failure_alerts import (
    FailureAlertContext,
    classify_failure_alert,
    format_failure_alert_message,
    format_recovery_alert_message,
)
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
from app.services.notification_incidents import NotificationIncidentStore
from app.services.notification_preferences import (
    FAILURE_COOLDOWN_SECONDS,
    INCIDENT_REMINDER_SECONDS,
    NotificationCooldowns,
    NotificationPreferences,
)
from app.services.url_resolver import ExternalUrlResolver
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
        incident_store: NotificationIncidentStore | None = None,
        metrics_registry: Any = None,
    ) -> None:
        self._settings = settings
        preferences = NotificationPreferences(config, self._get_overrides)
        super().__init__(config, preferences, clock or time.time, transport_factory)
        self._cooldowns = NotificationCooldowns()
        self._viewing_guard = viewing_guard
        self.incident_store = incident_store or NotificationIncidentStore(clock=self._clock)
        self._metrics = metrics_registry

    def _safe_action_url(self) -> str | None:
        settings_obj = cast(Any, self.settings) if hasattr(self.settings, "get_external_url_override") else None
        return ExternalUrlResolver(self.config, settings_obj).build("/")

    def _record_failure_metric(self, ctx: FailureAlertContext, disposition: str) -> None:
        if self._metrics is not None and hasattr(self._metrics, "record_failure_alert"):
            self._metrics.record_failure_alert(ctx.category, ctx.tracker, ctx.reason_code, disposition)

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
        policy = self._preferences.failure_policy()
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
            "notify_on_queue_stalled": self._is_event_enabled(
                "notify_on_queue_stalled", "NOTIFY_ON_QUEUE_STALLED", True
            ),
            "notify_on_token_expiry": self._is_event_enabled("notify_on_token_expiry", "NOTIFY_ON_TOKEN_EXPIRY", True),
            "notify_on_upcoming_drops": self._is_event_enabled(
                "notify_on_upcoming_drops", "NOTIFY_ON_UPCOMING_DROPS", False
            ),
            "weekly_digest_enabled": self._is_event_enabled("weekly_digest_enabled", "WEEKLY_DIGEST_ENABLED", False),
            "failure_alerts": {
                "categories": dict(policy.categories),
                "transient_retry_alerts": policy.transient_retry_alerts,
                "incident_reminder_24h": policy.incident_reminder_24h,
                "incident_recovery_alerts": policy.incident_recovery_alerts,
                "tracker_overrides": dict(policy.tracker_overrides),
            },
        }

    def preview_failure_policy(
        self,
        *,
        category: str = "watch_history",
        tracker: str = "trakt",
        user: str = "",
        is_terminal: bool = True,
    ) -> dict[str, Any]:
        """Evaluate failure alert precedence and destinations without mutating state."""
        policy = self._preferences.failure_policy()
        mode, mode_reason = policy.resolve_mode(category, tracker)
        route = self._preferences.route("failure")
        configured = sorted(self._configured_operational_channels(route.destinations))
        profile_ok = route.includes_profile(user)
        would_send = True
        reason = mode_reason
        if mode == "off":
            would_send = False
        elif not is_terminal and not policy.transient_retry_alerts and mode != "all":
            would_send = False
            reason = "Transient retry alerts are disabled by policy."
        elif not profile_ok:
            would_send = False
            reason = "User profile is excluded from the failure route subscription."
        elif not configured:
            would_send = False
            reason = "No configured channels are selected on the failure route."

        if mode == "first_incident":
            cooldown_summary = (
                "One alert per unresolved incident (24h aggregate reminder enabled)."
                if policy.incident_reminder_24h
                else "One alert per unresolved incident until resolved."
            )
        elif mode == "off":
            cooldown_summary = "Alerts disabled for this category/tracker; sync and logs are unaffected."
        else:
            cooldown_summary = "30-minute per-operation/channel cooldown for repeated terminal failures."

        effective_severity = "high" if route.severity == "normal" else route.severity
        return {
            "category": category,
            "tracker": tracker,
            "effective_mode": mode,
            "would_send": would_send,
            "reason": reason,
            "destinations": configured,
            "severity": effective_severity,
            "cooldown_summary": cooldown_summary,
        }

    async def send_failure_alert(
        self,
        media: ParsedMedia | None,
        failed_tracker: str,
        error_msg: str,
        user: str = "",
        is_retryable: bool = False,
        client: Optional[httpx.AsyncClient] = None,
        *,
        operation: str | None = None,
        result: Any = None,
        operation_id: str | None = None,
        is_household: bool = False,
        account_scope: str | None = None,
        partial_success_trackers: tuple[str, ...] | list[str] = (),
        retry_disposition: str | None = None,
        redact_title: bool = False,
        context: FailureAlertContext | None = None,
    ) -> bool:
        """Send a policy-governed, incident-deduplicated failure alert."""
        policy = self._preferences.failure_policy()
        ctx = context or classify_failure_alert(
            media,
            failed_tracker,
            str(error_msg or ""),
            user=user,
            is_retryable=is_retryable,
            operation=operation,
            result=result,
            operation_id=operation_id,
            is_household=is_household,
            account_scope=account_scope,
            partial_success_trackers=partial_success_trackers,
            retry_disposition=retry_disposition,
            redact_title=redact_title,
        )
        mode, _mode_reason = policy.resolve_mode(ctx.category, ctx.tracker)
        if mode == "off":
            self._record_failure_metric(ctx, "disabled" if not policy.master_enabled else "suppressed")
            return False

        if not ctx.is_terminal and not policy.transient_retry_alerts and mode != "all":
            self._record_failure_metric(ctx, "suppressed")
            return False

        now = self._clock()
        if (
            ctx.reason_code == "auth_required"
            and self._is_event_enabled("notify_on_token_expiry", "NOTIFY_ON_TOKEN_EXPIRY", True)
            and self._cooldowns.has_recent_token(ctx.tracker, now)
        ):
            self._record_failure_metric(ctx, "suppressed")
            return False

        route = self._preferences.route("failure")
        if not route.includes_profile(ctx.user):
            self._record_failure_metric(ctx, "suppressed")
            return False

        if (
            media is not None
            and self._viewing_guard is not None
            and is_viewing_observation(media.event)
            and not self._viewing_guard(media).eligible
        ):
            self._record_failure_metric(ctx, "suppressed")
            return False

        configured_destinations = self._configured_operational_channels(route.destinations)
        if not configured_destinations:
            self._record_failure_metric(ctx, "suppressed")
            return False

        reminder_seconds = float(INCIDENT_REMINDER_SECONDS) if policy.incident_reminder_24h else None
        reservation = self.incident_store.begin_delivery(
            ctx,
            configured_destinations,
            mode,
            cooldown_seconds=float(FAILURE_COOLDOWN_SECONDS),
            reminder_seconds=reminder_seconds,
            now=now,
        )
        if reservation.suppressed or not reservation.allowed_channels:
            logger.debug("Suppressing duplicate failure alert (%s)", reservation.incident_key)
            self._record_failure_metric(ctx, "suppressed")
            return False

        title, message = format_failure_alert_message(
            ctx,
            action_url=self._safe_action_url(),
            is_reminder=reservation.is_reminder,
            suppressed_count=reservation.suppressed_count_before,
        )
        severity = "high" if route.severity == "normal" else route.severity
        outcomes: dict[str, bool] = {}
        try:
            delivery_coro = self._deliver_operational_notification_per_channel(
                reservation.allowed_channels,
                severity,
                title,
                message,
                client=client,
            )
            if media is not None:
                outcomes = await self._with_viewing_guard(media, delivery_coro)
            else:
                outcomes = await delivery_coro
        except Exception:
            logger.warning("Failure alert delivery raised unexpectedly; preserving scrobbling.")
            outcomes = {ch: False for ch in reservation.allowed_channels}
        finally:
            self.incident_store.finish_delivery(
                reservation.incident_key,
                reservation.token,
                outcomes,
                now=self._clock(),
            )

        succeeded_count = sum(1 for ok in outcomes.values() if ok)
        if succeeded_count == len(reservation.allowed_channels) and succeeded_count > 0:
            self._record_failure_metric(ctx, "sent")
            return True
        if succeeded_count > 0:
            self._record_failure_metric(ctx, "partial")
            return True
        self._record_failure_metric(ctx, "failed")
        return False

    async def record_recovery(
        self,
        tracker: str,
        account_scope: str,
        operation_kind: str,
        *,
        client: Optional[httpx.AsyncClient] = None,
    ) -> bool:
        """Close matching open incidents on confirmed delivery and optionally notify."""
        resolved = self.incident_store.record_recovery(tracker, account_scope, operation_kind, now=self._clock())
        if not resolved:
            return False
        policy = self._preferences.failure_policy()
        if not policy.master_enabled or not policy.incident_recovery_alerts:
            return False
        title, message = format_recovery_alert_message(
            tracker,
            account_scope,
            operation_kind,
            action_url=self._safe_action_url(),
        )
        delivered = await self.send_operational_notification(
            "failure",
            title,
            message,
            severity="normal",
            client=client,
        )
        if delivered and self._metrics is not None and hasattr(self._metrics, "record_failure_alert"):
            self._metrics.record_failure_alert(
                str(resolved[0].get("category") or "operational"),
                str(resolved[0].get("tracker") or tracker),
                str(resolved[0].get("reason_code") or "unknown_failure"),
                "recovered",
            )
        return delivered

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
        if not self._is_event_enabled("notify_on_token_expiry", "NOTIFY_ON_TOKEN_EXPIRY", True):
            return False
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

    async def send_queue_stalled_alert(
        self,
        failed_count: int,
        confirm_required_count: int = 0,
        client: Optional[httpx.AsyncClient] = None,
        *,
        stale_pending_count: int = 0,
        oldest_pending_age_minutes: float | None = None,
        repair_required_count: int = 0,
        bypass_cooldown: bool = False,
    ) -> bool:
        """Send a privacy-safe summary when queued items are stalled, stale, or require confirmation/repair."""
        failed = max(0, int(failed_count))
        confirm_required = max(0, int(confirm_required_count))
        stale_pending = max(0, int(stale_pending_count))
        repair_required = max(0, int(repair_required_count))
        total = failed + confirm_required + stale_pending + repair_required
        if total <= 0:
            return False
        if not self._is_event_enabled("notify_on_queue_stalled", "NOTIFY_ON_QUEUE_STALLED", True):
            return False

        now = self._clock()
        if not bypass_cooldown and not self._cooldowns.begin_operational("queue_stalled", now):
            return False

        delivered = False
        try:
            parts: list[str] = []
            if failed:
                parts.append(f"{failed} failed")
            if repair_required:
                parts.append(f"{repair_required} awaiting identity repair (Fix Match)")
            if confirm_required:
                parts.append(f"{confirm_required} awaiting manual confirmation")
            if stale_pending:
                if oldest_pending_age_minutes is not None:
                    parts.append(f"{stale_pending} pending over threshold (oldest {oldest_pending_age_minutes:.0f}m)")
                else:
                    parts.append(f"{stale_pending} pending over threshold")
            summary = " and ".join(parts)
            title = "Offline queue attention needed"
            message = (
                f"{total} queued delivery item(s) need review ({summary}). "
                "Open the Queue Inspector in Operations (Live Activity & Scrobble History) to retry or dismiss them."
            )
            delivered = await self.send_operational_notification(
                "queue_recovery",
                title,
                message,
                severity="high",
                client=client,
            )
        finally:
            if not bypass_cooldown:
                self._cooldowns.finish_operational("queue_stalled", now if delivered else None)
        if delivered:
            logger.info(
                "Dispatched queue stalled alert (%d failed, %d repair_required, %d confirm_required, %d stale_pending)",
                failed,
                repair_required,
                confirm_required,
                stale_pending,
            )
        return delivered

    async def send_backup_failure_alert(
        self,
        error_summary: str,
        client: Optional[httpx.AsyncClient] = None,
    ) -> bool:
        """Send a throttled daily operational alert when an automated local backup fails."""
        if not self._is_event_enabled("notify_on_failure", "NOTIFY_ON_FAILURE", True):
            return False

        now = self._clock()
        if not self._cooldowns.begin_operational("backup_schedule_failure", now):
            return False

        delivered = False
        try:
            cleaned = " ".join(str(error_summary or "Unknown error").split())[:160]
            message = (
                f"Automated local backup failed: {cleaned}. "
                "Check System -> Backup and restore or application logs for details."
            )
            delivered = await self.send_operational_notification(
                "failure",
                "Scheduled backup failed",
                message,
                severity="high",
                client=client,
            )
        finally:
            self._cooldowns.finish_operational("backup_schedule_failure", now if delivered else None)
        if delivered:
            logger.info("Dispatched scheduled backup failure alert")
        return delivered

    async def send_upcoming_drop_alert(
        self,
        *,
        title: str,
        subtitle: str,
        air_date: str,
        is_premiere: bool = False,
        is_cowatch: bool = False,
        client: Optional[httpx.AsyncClient] = None,
    ) -> bool:
        """Dispatch an opt-in notification for an upcoming premiere or Co-Watch episode drop."""
        if not self._is_event_enabled("notify_on_upcoming_drops", "NOTIFY_ON_UPCOMING_DROPS", False):
            return False
        if is_cowatch and is_premiere:
            heading = "Co-Watch Premiere Dropping"
        elif is_premiere:
            heading = "Season Premiere Dropping"
        else:
            heading = "Co-Watch Episode Dropping"
        clean_title = " ".join(str(title or "Upcoming episode").split())[:120]
        clean_subtitle = " ".join(str(subtitle or "").split())[:120]
        date_part = str(air_date or "").strip()[:10] or "Soon"
        message = (
            f"{clean_title} ({clean_subtitle}) — {date_part}" if clean_subtitle else f"{clean_title} — {date_part}"
        )
        delivered = await self.send_operational_notification(
            "digest",
            heading,
            message,
            client=client,
        )
        if delivered:
            logger.info("Dispatched upcoming drop alert (%s)", heading)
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
