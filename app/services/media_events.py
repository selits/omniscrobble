"""Normalized live-media workflows with explicit per-application dependencies."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Coroutine, Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime, timezone, tzinfo
from typing import TYPE_CHECKING, Any, Protocol, cast

from app.media_identity import echo_keys
from app.plex_parser import ParsedMedia
from app.services.automation_review import REVIEW_MEDIA_EXCLUDED_FIELDS, ReviewEvidence
from app.services.completion_policy import CompletionPolicy
from app.services.decision_trace import (
    build_automation_rule_step,
    build_base_trace,
    build_delivery_step,
    build_progress_step,
    build_threshold_step,
    make_trace_step,
    normalize_source_label,
    record_decision_trace,
)
from app.services.eligibility import OBSERVATION_EXCLUDED_REASON, blocked_media_send, is_viewing_observation
from app.services.failure_alerts import opaque_account_scope
from app.services.log_manager import sanitize_credentials
from app.services.operation_conversion import saved_observation_context, source_facts_from_media
from app.services.playback_manager import PLEX_COMPLETION_OFFSET_MAX_AGE, PLEX_ORDERED_EVENTS, measured_progress
from app.services.result_normalizer import (
    DeliveryState,
    RetryDisposition,
    delivery_outcome,
    is_definite_identity_rejection,
    normalize_result,
    trakt_history_result,
    trakt_rating_result,
)

if TYPE_CHECKING:
    from app.clients.trakt_client import TraktClient
    from app.config import Config
    from app.metrics import MetricsRegistry
    from app.services.automation_rules import AutomationRulesManager
    from app.services.cowatch_manager import CowatchManager
    from app.services.identity_resolver import MediaIdentityResolver
    from app.services.loop_prevention import LoopPreventionManager
    from app.services.match_override_manager import MatchOverrideManager
    from app.services.multi_tracker import MultiTrackerManager
    from app.services.notifier import Notifier
    from app.services.playback_manager import PlaybackManager
    from app.services.queue_manager import LiveCompletionRetry, PreparedSimklCompletion, QueueManager
    from app.services.reverse_sync_manager import ReverseSyncManager
    from app.services.settings_manager import SettingsManager
    from app.services.user_manager import UserClientManager


@dataclass(frozen=True)
class PlexTerminalProgress:
    media: ParsedMedia | None
    pending: bool = False


class EventLog(Protocol):
    def __call__(
        self,
        media: ParsedMedia,
        action: str,
        result: dict[str, Any],
        cowatch_status: dict[str, Any] | None = None,
        rule_evaluation: dict[str, Any] | None = None,
        review_payload: dict[str, Any] | None = None,
        review_evidence: ReviewEvidence | None = None,
        decision_trace: list[dict[str, Any]] | None = None,
    ) -> str: ...


class CowatchDelivery(Protocol):
    async def __call__(
        self,
        parsed: ParsedMedia,
        action: str,
        targets: list[str],
        event_id: str,
        selected_trackers: list[str] | None = None,
        *,
        revalidate_targets: bool = False,
        source_service: str | None = None,
        session_override: str | None = None,
    ) -> None: ...


class TrackerDelivery(Protocol):
    async def __call__(
        self,
        parsed: ParsedMedia,
        action_taken: str,
        event: str,
        progress: float,
        event_id: str | None = None,
        *,
        prepared_simkl: PreparedSimklCompletion | None = None,
    ) -> None: ...


@dataclass(kw_only=True)
class MediaEventProcessor:
    """Stateless workflow over owned services, counters and delivery callbacks.

    HTTP authentication and server parsing belong to the ingestion boundary.
    Policy, playback and dispatch stay here so direct, webhook and approved
    review events execute the same characterized workflow.
    """

    config: type[Config]
    settings_mgr: SettingsManager
    playback_mgr: PlaybackManager
    queue_mgr: QueueManager
    user_mgr: UserClientManager
    trakt: TraktClient
    multi_tracker: MultiTrackerManager
    automation_rules_mgr: AutomationRulesManager
    cowatch_mgr: CowatchManager
    loop_prevention: LoopPreventionManager
    reverse_sync_mgr: ReverseSyncManager
    notifier: Notifier
    metrics_registry: MetricsRegistry
    scrobble_stats: dict[str, int]
    logger: logging.Logger
    now: Callable[[tzinfo | None], datetime]
    log_event: EventLog
    record_watch_stat: Callable[[ParsedMedia], None]
    create_task: Callable[[Coroutine[Any, Any, Any]], asyncio.Task[Any]]
    execute_cowatch_sync_for_event: CowatchDelivery
    execute_multi_tracker_dispatch: TrackerDelivery
    record_mirror_delivery: Callable[..., Coroutine[Any, Any, None]]
    update_event_tracker_delivery: Callable[[str, dict[str, str], dict[str, Any]], None]
    _tracker_delivery_from_result: Callable[[dict[str, Any], str], dict[str, str]]
    record_queue_delivery: Callable[[str, str, int, str, str, int], None]
    refresh_plex_terminal_progress: Callable[[ParsedMedia], Awaitable[PlexTerminalProgress]] | None = None
    match_override_mgr: MatchOverrideManager | None = None
    identity_resolver: MediaIdentityResolver | None = None
    on_media_completed: Callable[[ParsedMedia], Coroutine[Any, Any, Any]] | None = None

    record_webhook_request: bool = True

    def _record_request(self, endpoint: str, status: int) -> None:
        if self.record_webhook_request:
            self.metrics_registry.record_request(endpoint, status)

    @property
    def completion_policy(self) -> CompletionPolicy:
        return self.multi_tracker.completion_policy

    def _enqueue_retry(
        self,
        event_type: str,
        payload: dict[str, Any],
        error: str,
        username: str,
        *,
        response: Any = None,
        interrupted: bool = False,
        attempted: bool = True,
        media: ParsedMedia | None = None,
        source_service: str | None = None,
        live_completion: bool | None = None,
    ) -> int:
        """Save ambiguous history as failed; only rejected or unattempted writes retry."""
        status = "pending"
        if attempted and event_type in {"sync_history", "scrobble_stop", "simkl_sync_history"}:
            outcome = delivery_outcome(
                response if response is not None else {"status": "error", "error": error},
                duplicate_sensitive=True,
                interrupted=interrupted,
            )
            status = outcome.queue_status
            if outcome.retry == RetryDisposition.CONFIRM_HISTORY:
                error = "Outcome uncertain after live delivery; retry may duplicate watch history."
            elif outcome.status_code in {401, 403} and live_completion and event_type != "simkl_sync_history":
                error = f"HTTP {outcome.status_code}: {error}"
        return self.queue_mgr.enqueue(
            event_type,
            payload,
            error=error,
            username=username,
            status=status,
            eligibility_media=media,
            source_service=source_service,
            live_completion=live_completion,
        )

    def _prepare_retry_status(self, result: dict[str, Any], item_ids: list[int]) -> None:
        if item_ids:
            items = (self.queue_mgr.get_item(item_id) for item_id in item_ids)
            result["queued"] = any(item is not None and item["status"] == "pending" for item in items)

    def _attach_retries(self, item_ids: list[int], event_id: str) -> None:
        self.queue_mgr.attach_event(item_ids, event_id)
        for item_id in item_ids:
            item = self.queue_mgr.get_item(item_id)
            if item and item["status"] == "failed":
                self.record_queue_delivery(event_id, item["event_type"], item_id, "failed", item["last_error"], 1)

    @staticmethod
    def is_temporary_error(result: Any) -> bool:
        return normalize_result(result).retryable

    @staticmethod
    def _definitely_rejected_completion(result: Any) -> bool:
        outcome = delivery_outcome(result, duplicate_sensitive=True)
        return (
            outcome.state == DeliveryState.FAILED
            and outcome.retry == RetryDisposition.NONE
            and outcome.status_code is not None
            and 400 <= outcome.status_code < 500
        )

    def _has_secondary_completion_destination(self, media: ParsedMedia) -> bool:
        if (
            media.media_type == "movie"
            and self.multi_tracker.letterboxd_client.is_enabled()
            and self.multi_tracker.eligibility.execution(media, "letterboxd", "history").eligible
        ):
            return True
        return any(
            self.settings_mgr.is_tracker_enabled(tracker) and client.is_enabled() and client.is_authenticated()
            for tracker, client in (
                ("simkl", self.multi_tracker.simkl_client),
                ("anilist", self.multi_tracker.anilist_client),
                ("mal", self.multi_tracker.mal_client),
            )
        )

    def _prepare_simkl_completion(
        self, media: ParsedMedia, *, native_stop: bool, watched_at: str, source_service: str | None
    ) -> PreparedSimklCompletion | None:
        client = self.multi_tracker.simkl_client
        if not (
            self.multi_tracker.eligibility.execution(media, "simkl", "history").eligible
            and client.is_enabled()
            and client.is_authenticated()
        ):
            return None
        return self.queue_mgr.prepare_simkl_completion(
            media, native_stop=native_stop, watched_at=watched_at, source_service=source_service
        )

    def _schedule_delivery(self, request: Coroutine[Any, Any, Any], *, completion: ParsedMedia | None) -> None:
        task = self.create_task(request)
        if completion is not None:
            self.playback_mgr.hold_completion_for_task(completion, task)

    def _trakt_skip(self, parsed: ParsedMedia, capability: str) -> dict[str, Any] | None:
        decision = self.multi_tracker.eligibility.execution(parsed, "trakt", capability)
        if decision.eligible:
            return None
        result: dict[str, Any] = {"status": "skipped", "reason": decision.reason}
        if decision.code == "tracker_paused":
            result["trackers"] = []
        return result

    def _collection_threshold_snapshot(self) -> tuple[bool, str | None]:
        info = self.settings_mgr.get_sync_collection_info()
        if info.get("effective"):
            return True, None
        detail = (
            "Collection sync disabled in dashboard settings"
            if info.get("source") == "dashboard"
            else "Collection sync disabled (SYNC_COLLECTION=false)"
        )
        return False, detail

    @staticmethod
    def _automation_rule_event(media: ParsedMedia, endpoint_name: str) -> dict[str, Any]:
        return {
            "server": media.server_type or endpoint_name,
            "library": media.library_section_title,
            "media_type": media.media_type,
            "device": media.device,
            "player": media.player,
            "user": media.username,
        }

    def _defer_plex_tracker_start(
        self,
        session: dict[str, Any] | None,
        media: ParsedMedia,
        client: TraktClient,
        event_id: str,
        trackers: Sequence[str],
        *,
        skip_automation_rules: bool = False,
    ) -> None:
        if session is None or media.realtime_progress_skip_reason is None:
            return
        selected = [
            tracker
            for tracker in trackers
            if tracker in {"trakt", "simkl"} and self.settings_mgr.is_tracker_enabled(tracker)
        ]
        if not selected:
            return
        session_key = session["key"]
        generation = session["_generation"]

        async def send(measured: ParsedMedia) -> None:
            if not skip_automation_rules:

                def permits_destination(tracker: str) -> bool:
                    evidence = self.playback_mgr.plex_automation_evidence(measured)
                    rule_event = self._automation_rule_event(evidence, "webhook")
                    evaluation = self.automation_rules_mgr.evaluate(rule_event)
                    decision = evaluation.get("decision", "allow")
                    return decision == "allow" or (decision == "route" and tracker in evaluation.get("trackers", ()))

                measured._plex_recovered_start_destination_guard = permits_destination
            result = await self.multi_tracker.dispatch_scrobble(
                "start", measured, client, measured.progress, selected_trackers=selected
            )
            delivery = self._tracker_delivery_from_result(result, "scrobble_start")
            raw_skipped = result.get("skipped")
            skipped = raw_skipped if isinstance(raw_skipped, dict) else {}
            reported = set(result.get("trackers") or ()) | set(skipped.keys())
            updates = {
                tracker: state for tracker, state in delivery.items() if tracker in selected and tracker in reported
            }
            if updates:
                self.update_event_tracker_delivery(event_id, updates, result | skipped)
                if updates.get("trakt") == "success":
                    self.playback_mgr.record_heartbeat_for_generation(session_key, generation)

        self.playback_mgr.defer_plex_start(session, send)

    def _publish_trace(self, trace: list[dict[str, Any]]) -> None:
        record_decision_trace(trace)
        if self.logger.isEnabledFor(logging.DEBUG):
            step = next((step for step in trace if step["gate"] == "progress"), None)
            if step is not None:
                self.logger.debug(
                    "Plex webhook viewing=%s event=%s source=%s reason=%s %s",
                    step.get("viewing_ref", "unknown"),
                    step["event"],
                    step["source"],
                    step["reason_code"],
                    step["detail"],
                )

    def _update_traced_playback(
        self, media: ParsedMedia, state: str, progress_step: dict[str, str] | None
    ) -> dict[str, Any]:
        session = self.playback_mgr.update_playback(media, state=state)
        if progress_step is not None and (reference := self.playback_mgr.viewing_reference(media)) is not None:
            progress_step["viewing_ref"] = reference
        return session

    @staticmethod
    def _mirror_source_server(endpoint_name: str) -> str:
        if endpoint_name in ("webhook", "plex", "poll_plex"):
            return "plex"
        if endpoint_name == "poll_jellyfin":
            return "jellyfin"
        if endpoint_name == "poll_emby":
            return "emby"
        return endpoint_name

    def _already_recorded(
        self,
        trace: list[dict[str, Any]],
        endpoint_name: str,
        *,
        media: ParsedMedia | None = None,
        suppression_reason: str = "same_viewing_completion_already_claimed",
    ) -> dict[str, Any]:
        reason = "Watch already recorded for this playback session"
        step = make_trace_step("threshold", "skip", reason)
        step["suppression_reason"] = suppression_reason
        if media is not None:
            self.playback_mgr.record_completion_suppression(
                media, event_origin=endpoint_name, suppression_reason=suppression_reason
            )
            if (reference := self.playback_mgr.viewing_reference(media)) is not None:
                step["viewing_ref"] = reference
        trace.append(step)
        self._publish_trace(trace)
        self._record_request(endpoint_name, 200)
        return {"status": "ignored", "reason": reason, "suppression_reason": suppression_reason}

    def _duplicate_transition(self, trace: list[dict[str, Any]], endpoint_name: str) -> dict[str, Any]:
        """Record a repeated playback state without dispatching it again."""
        reason = "Duplicate playback transition for active session"
        trace.append(make_trace_step("session", "skip", reason))
        self._publish_trace(trace)
        self._record_request(endpoint_name, 200)
        return {"status": "ignored", "reason": reason}

    @staticmethod
    def _completion_progress_value(media: ParsedMedia) -> float | None:
        """Withhold numeric 0.0 when Plex playback progress is actually unavailable."""
        return None if media.realtime_progress_skip_reason is not None else media.progress

    def _log_trakt_delivery(
        self,
        operation: str,
        title: str,
        *,
        scope: str,
        account: str,
        result: Any,
        client: Any = None,
    ) -> None:
        safe_title = sanitize_credentials(str(title or ""))
        safe_account = sanitize_credentials(str(account or "default"))
        status_code: int | None = None
        detail = ""
        if isinstance(result, dict):
            for key in ("status", "status_code", "http_status"):
                val = result.get(key)
                if isinstance(val, int) and not isinstance(val, bool):
                    status_code = val
                    break
            raw_detail = result.get("reason") or result.get("error") or result.get("retry_blocked") or ""
            detail = sanitize_credentials(str(raw_detail)) if raw_detail else ""
        if status_code is None:
            client_status = getattr(client, "last_http_status", None)
            if isinstance(client_status, int) and not isinstance(client_status, bool):
                status_code = client_status
        code_label = str(status_code) if status_code is not None else "unknown"
        outcome_state = normalize_result(result).state if isinstance(result, dict) else "failed"
        if isinstance(result, dict) and result.get("queued"):
            outcome_state = "queued"
        suffix = f" ({detail})" if detail else ""
        if outcome_state == "success":
            self.logger.info(
                "Trakt %s delivered (scope=%s account=%s http_status=%s): %s",
                operation,
                scope,
                safe_account,
                code_label,
                safe_title,
            )
        elif outcome_state == "queued":
            self.logger.warning(
                "Trakt %s queued (scope=%s account=%s http_status=%s): %s%s",
                operation,
                scope,
                safe_account,
                code_label,
                safe_title,
                suffix,
            )
        elif outcome_state == "skipped":
            self.logger.info(
                "Trakt %s skipped (scope=%s account=%s): %s%s",
                operation,
                scope,
                safe_account,
                safe_title,
                suffix,
            )
        else:
            log_fn = self.logger.warning if status_code in (401, 404, 422, 429) else self.logger.error
            log_fn(
                "Trakt %s failed (scope=%s account=%s http_status=%s): %s%s",
                operation,
                scope,
                safe_account,
                code_label,
                safe_title,
                suffix,
            )

    @staticmethod
    def _completion_ends_playback(media: ParsedMedia) -> bool:
        """Distinguish a provider stop normalized to scrobble from a watched signal during playback."""
        return (
            media.event == "media.stop"
            or saved_observation_context(media, source_facts_from_media(media)).provenance.playback_ended
        )

    async def execute_automation_route(
        self,
        parsed: ParsedMedia,
        evaluation: dict[str, Any],
        endpoint_name: str,
        *,
        progress_step: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Dispatch one matched route rule through existing tracker and household services."""
        if not self.multi_tracker.eligibility.admits_observation(parsed, endpoint_name):
            self._record_request(endpoint_name, 200)
            return {"status": "ignored", "reason": OBSERVATION_EXCLUDED_REASON}
        source_label = normalize_source_label(parsed.server_type, endpoint_name)
        decision = self.settings_mgr.is_media_allowed(parsed)
        if not decision[0]:
            bypass_trace = build_base_trace(
                source=source_label,
                media_filter_status="skip",
                media_filter_detail=decision[1],
                include_incognito=False,
            )
            self._publish_trace(bypass_trace)
            return {"status": "skipped", "reason": decision[1], "rule": evaluation.get("matched_rule")}
        trace = build_base_trace(source=source_label)
        applied_override: dict[str, Any] | None = None
        if self.match_override_mgr is not None:
            parsed, applied_override = self.match_override_mgr.apply_to_media(parsed, record_hit=False)
            if applied_override is not None and self.multi_tracker.eligibility.live_viewing(parsed).eligible:
                self.match_override_mgr.record_hit(str(applied_override["id"]))
                trace.append(
                    make_trace_step(
                        "match_override",
                        "pass",
                        f"Applied catalog override {str(applied_override.get('id') or '')[:8]}",
                    )
                )
        if self.identity_resolver is not None and (
            applied_override is not None or self.multi_tracker.eligibility.live_viewing(parsed).eligible
        ):
            parsed = await self.identity_resolver.resolve(parsed, override_applied=applied_override is not None)
        if progress_step is not None:
            trace.append(progress_step)
        trace.append(build_automation_rule_step(evaluation))
        event = parsed.event
        completion = self.completion_policy.decide(
            parsed.media_type,
            self._completion_progress_value(parsed),
            corroborated_plex_watched=(parsed.event == "media.scrobble" and parsed._plex_corroborated_watched),
        )
        threshold = completion.required_threshold
        if event == "media.scrobble" and not completion.eligible:
            if self._completion_ends_playback(parsed):
                finished = self.playback_mgr.stop_playback(parsed)
                if not (finished and finished.get("scrobbled")) and any(
                    str(tracker).lower() == "simkl" for tracker in evaluation.get("trackers", [])
                ):
                    await self.multi_tracker.dispatch_scrobble(
                        "stop", parsed, self.trakt, parsed.progress, selected_trackers=["simkl"]
                    )
            else:
                self.playback_mgr.observe_deferred_completion(parsed)
            if completion.progress is None:
                self.logger.info(
                    "Completion deferred: %s; source %s, event %s, progress unavailable, required %.1f%%; "
                    "This operation did not dispatch watched history.",
                    sanitize_credentials(parsed.title),
                    source_label,
                    event,
                    threshold,
                )
            else:
                self.logger.info(
                    "Completion deferred: %s; source %s, event %s, progress %.1f%%, required %.1f%%; "
                    "This operation did not dispatch watched history.",
                    sanitize_credentials(parsed.title),
                    source_label,
                    event,
                    parsed.progress,
                    threshold,
                )
            threshold_step = build_threshold_step(
                event=event,
                media_type=parsed.media_type,
                progress=None if parsed.realtime_progress_skip_reason else parsed.progress,
                threshold=threshold,
                already_scrobbled=False,
                corroborated_plex_watched=(parsed.event == "media.scrobble" and parsed._plex_corroborated_watched),
            )
            if threshold_step:
                trace.append(threshold_step)
            self._publish_trace(trace)
            self._record_request(endpoint_name, 200)
            return {
                "status": "deferred",
                "reason": "below_completion_threshold",
                "progress": parsed.progress,
                "threshold": threshold,
            }
        route_queue_username = parsed.username
        try:
            active_client = self.user_mgr.get_client(parsed.username)
        except ValueError:
            active_client = self.trakt
        if not active_client.is_authenticated():
            active_client = self.trakt
            route_queue_username = "default"
        if active_client is self.trakt:
            route_queue_username = "default"

        requested_trackers = [str(item).lower() for item in evaluation.get("trackers", [])]
        profiles = [str(item).strip() for item in evaluation.get("profiles", []) if str(item).strip()]
        aliases = {"myanimelist": "mal"}
        requested_trackers = list(dict.fromkeys(aliases.get(item, item) for item in requested_trackers))
        selected = self.multi_tracker.active_targets(requested_trackers, active_client)
        profiles = list(
            dict.fromkeys(profile for profile in profiles if profile.lower() != (parsed.username or "").lower())
        )
        result: dict[str, Any] = {"status": "success", "automation": evaluation, "trackers": [], "skipped": {}}
        action_taken = "automation_route"
        playback_media = parsed
        started_session = None
        queued_item_ids: list[int] = []
        simkl_retry = None
        prepared_simkl = None
        released_rejection = False
        source_service = "standalone" if endpoint_name == "api_scrobble" else None

        def enqueue_route(
            event_type: str, payload: dict[str, Any], reason: str, response: Any = None, *, interrupted: bool = False
        ) -> None:
            queued_item_ids.append(
                self._enqueue_retry(
                    event_type,
                    payload,
                    reason,
                    route_queue_username,
                    response=response,
                    interrupted=interrupted,
                    media=parsed,
                    source_service=source_service,
                    live_completion=(
                        parsed.event in {"media.scrobble", "media.stop"}
                        and self.completion_policy.decide(
                            parsed.media_type,
                            self._completion_progress_value(parsed),
                            corroborated_plex_watched=(
                                parsed.event == "media.scrobble" and parsed._plex_corroborated_watched
                            ),
                        ).eligible
                    ),
                )
            )

        if event in {"media.play", "media.resume"}:
            action_taken = "scrobble_start"
            if self.playback_mgr.is_scrobbled(parsed) or self.playback_mgr.is_completion_in_flight(parsed):
                return self._already_recorded(trace, endpoint_name, media=parsed)
            if self.playback_mgr.suppress_duplicate_transition(parsed, "playing"):
                return self._duplicate_transition(trace, endpoint_name)
            playback_media = self._resume_delivery_media(parsed)
            if event == "media.play":
                self.playback_mgr.clear_completion_claim(parsed)
            started_session = self._update_traced_playback(parsed, "playing", progress_step)
            playback_media._plex_viewing_generation = parsed._plex_viewing_generation
            if started_session["scrobbled"]:
                return self._already_recorded(trace, endpoint_name, media=parsed)
            if selected:
                result = await self.multi_tracker.dispatch_scrobble(
                    "start", playback_media, active_client, playback_media.progress, selected_trackers=selected
                )
        elif event == "media.pause":
            action_taken = "scrobble_pause"
            if self.playback_mgr.suppress_duplicate_transition(parsed, "paused"):
                return self._duplicate_transition(trace, endpoint_name)
            if self._update_traced_playback(parsed, "paused", progress_step)["scrobbled"]:
                return self._already_recorded(trace, endpoint_name, media=parsed)
            if selected:
                result = await self.multi_tracker.dispatch_scrobble(
                    "pause", parsed, active_client, parsed.progress, selected_trackers=selected
                )
        elif event in {"media.stop", "media.scrobble"}:
            ends_playback = self._completion_ends_playback(parsed)
            has_completion_destination = bool(selected or profiles)
            if completion.eligible and has_completion_destination and not self.playback_mgr.claim_completion(parsed):
                if ends_playback:
                    self.playback_mgr.stop_playback(parsed)
                return {
                    **self._already_recorded(trace, endpoint_name, media=parsed),
                    "rule": evaluation.get("matched_rule"),
                }
            finished = self.playback_mgr.stop_playback(parsed) if ends_playback else None
            if (finished and finished.get("scrobbled")) or (
                event == "media.scrobble" and self.playback_mgr.is_scrobbled(parsed)
            ):
                return {
                    **self._already_recorded(trace, endpoint_name, media=parsed),
                    "rule": evaluation.get("matched_rule"),
                }
            action = "scrobble" if event == "media.scrobble" else "stop"
            if (
                has_completion_destination
                and not ends_playback
                and self.multi_tracker.eligibility.live_viewing(parsed).eligible
            ):
                self.playback_mgr.mark_scrobbled(parsed)
            action_taken = (
                "mark_watched"
                if event == "media.scrobble"
                else (
                    "scrobble_stop"
                    if parsed.progress >= self.settings_mgr.get_effective_threshold(parsed.media_type)
                    else "playback_stopped"
                )
            )
            history_write = completion.eligible and not completion.uses_native_stop
            watched_at = self.now(timezone.utc).isoformat() if completion.eligible else None
            if watched_at is not None and "simkl" in selected:
                prepared_simkl = self._prepare_simkl_completion(
                    parsed,
                    native_stop=event == "media.stop" and completion.uses_native_stop,
                    watched_at=watched_at,
                    source_service=source_service,
                )

            trakt_reserved = False
            trakt_retry: LiveCompletionRetry | None = None

            def remember_trakt_interruption(item: LiveCompletionRetry) -> None:
                nonlocal trakt_retry
                trakt_retry = item

            async def send_trakt_completion(
                event_type: str, payload: dict[str, Any], send: Callable[[], Awaitable[dict[str, Any]]]
            ) -> dict[str, Any]:
                nonlocal trakt_reserved, trakt_retry
                if (blocked := blocked_media_send()) is not None:
                    return blocked
                with self.queue_mgr.reserve_live_completion(
                    event_type,
                    payload,
                    parsed,
                    username=route_queue_username,
                    source_service=source_service,
                    watched_at=watched_at,
                    on_interrupted=remember_trakt_interruption,
                ) as item_id:
                    trakt_reserved = True
                    response = await send()
                    trakt_retry = self.queue_mgr.finish_live_completion(
                        event_type, item_id, response, retain_rejection=True
                    )
                    return response

            async def send_simkl_completion(
                send: Callable[[], Awaitable[Any]], native_stop: bool, timestamp: str
            ) -> Any:
                nonlocal simkl_retry
                response, simkl_retry = await self.queue_mgr.send_simkl_completion(
                    parsed, send, native_stop=native_stop, watched_at=timestamp, prepared=prepared_simkl
                )
                return response

            if selected:
                reservation = self.playback_mgr.completion_delivery(parsed) if completion.eligible else nullcontext()
                with reservation:
                    result = await self.multi_tracker.dispatch_scrobble(
                        action,
                        parsed,
                        active_client,
                        parsed.progress,
                        selected_trackers=selected,
                        watched_at=watched_at,
                        simkl_completion_send=send_simkl_completion,
                        trakt_completion_send=send_trakt_completion,
                    )
            threshold = self.settings_mgr.get_effective_threshold(parsed.media_type)
            if "trakt" in selected:
                trakt_result = result.get("trakt")
                interrupted = isinstance(trakt_result, dict) and trakt_result.get("interrupted") is True
                outcome = delivery_outcome(
                    trakt_result, duplicate_sensitive=completion.eligible, interrupted=interrupted
                )
                if outcome.state == DeliveryState.SUCCESS:
                    record_recovery = getattr(self.notifier, "record_recovery", None)
                    if callable(record_recovery):
                        op_kind = "watch_history" if completion.eligible else "realtime_playback"
                        self.create_task(record_recovery("trakt", "primary", op_kind))
                rejected = completion.eligible and self._definitely_rejected_completion(trakt_result)
                identity_rejection = completion.eligible and is_definite_identity_rejection(trakt_result)
                trakt_only = (
                    selected == ["trakt"] and not profiles and not self.settings_mgr.is_multi_server_mirroring_enabled()
                )
                released_rejection = rejected and trakt_only
                if released_rejection:
                    # Keep definite identity rejections in the queue for Fix Match repair;
                    # only discard non-identity 4xx rejections. Always release the playback
                    # claim so a subsequent valid completion can succeed.
                    if trakt_retry is not None:
                        if identity_rejection:
                            queued_item_ids.append(trakt_retry.item_id)
                        else:
                            self.queue_mgr.discard_item(trakt_retry.item_id)
                    self.playback_mgr.release_rejected_completion(parsed)
                elif trakt_retry is not None:
                    queued_item_ids.append(trakt_retry.item_id)
                elif not trakt_reserved and (outcome.retry != RetryDisposition.NONE or rejected):
                    event_type = "sync_history" if history_write else "scrobble_stop"
                    payload = (
                        parsed.to_trakt_history_payload(watched_at=watched_at)
                        if history_write
                        else parsed.to_trakt_scrobble_payload()
                    )
                    enqueue_route(
                        event_type,
                        payload,
                        str(cast(dict[str, Any], trakt_result).get("error", "")),
                        trakt_result,
                        interrupted=interrupted,
                    )
                    result["queued"] = True
            if simkl_retry is not None:
                result["simkl"] = {
                    "status": simkl_retry.state,
                    "queued": simkl_retry.state == "queued",
                    "reason": simkl_retry.reason,
                }
            if (
                has_completion_destination
                and not released_rejection
                and (event == "media.scrobble" or (action == "stop" and parsed.progress >= threshold))
            ) and self.multi_tracker.eligibility.live_viewing(parsed).eligible:
                self.record_watch_stat(parsed)
        elif event == "media.rate":
            if selected:
                result = await self.multi_tracker.dispatch_rating(
                    parsed, active_client, int(parsed.rating or 10), selected_trackers=selected
                )
            action_taken = "rate"
            self.scrobble_stats["ratings"] = self.scrobble_stats.get("ratings", 0) + 1
            if "trakt" in selected and self.is_temporary_error(result.get("trakt")):
                enqueue_route("sync_ratings", parsed.to_trakt_rating_payload(), str(result["trakt"].get("error", "")))
                result["queued"] = True
            elif "trakt" in selected and delivery_outcome(result.get("trakt")).state == DeliveryState.SUCCESS:
                record_recovery = getattr(self.notifier, "record_recovery", None)
                if callable(record_recovery):
                    self.create_task(record_recovery("trakt", "primary", "rating"))
        elif event == "library.new":
            action_taken = "collection"
            collection_enabled = self.settings_mgr.is_sync_collection_enabled()
            source = str(self.settings_mgr.get_sync_collection_info().get("source") or "unknown")
            if "trakt" in selected and collection_enabled:
                collection_payload = parsed.to_trakt_collection_payload()
                collection_result = self._trakt_skip(parsed, "collection")
                if collection_result is None:
                    collection_result = await self.multi_tracker.eligibility.send(
                        parsed, "trakt", "collection", active_client.sync_collection(collection_payload)
                    )
                if collection_result.get("status") == "skipped" or collection_result.get("send_blocked") is True:
                    if (
                        collection_result.get("code") == "collection_disabled"
                        or not self.settings_mgr.is_sync_collection_enabled()
                    ):
                        self.metrics_registry.record_collection_policy("plex_routed", "blocked", source)
                    result = {
                        "status": "skipped",
                        "reason": str(collection_result.get("reason") or "Collection sync skipped."),
                        "automation": evaluation,
                        "trackers": [],
                        "skipped": {"trakt": collection_result},
                    }
                else:
                    if not collection_result.get("suppressed"):
                        self.metrics_registry.record_collection_policy("plex_routed", "attempted", source)
                    result = {
                        "status": "success",
                        "trackers": ["trakt"],
                        "trakt": collection_result,
                        "automation": evaluation,
                    }
                    if (
                        self.is_temporary_error(collection_result)
                        and self.settings_mgr.is_sync_collection_enabled()
                        and not collection_result.get("retry_blocked")
                    ):
                        enqueue_route("sync_collection", collection_payload, str(collection_result.get("error", "")))
                        result["queued"] = True
                        result["status"] = "queued"
                        self.metrics_registry.record_collection(parsed.media_type, "queued")
                        self.scrobble_stats["collections"] = self.scrobble_stats.get("collections", 0) + 1
                    else:
                        outcome = delivery_outcome(collection_result)
                        self.metrics_registry.record_collection(parsed.media_type, outcome.legacy_state)
                        result["status"] = outcome.legacy_state
                        if outcome.state in (DeliveryState.SUCCESS, DeliveryState.RETRY_PENDING):
                            self.scrobble_stats["collections"] = self.scrobble_stats.get("collections", 0) + 1
                        if outcome.category == "collection_limit_reached":
                            self.create_task(
                                self.notifier.send_failure_alert(
                                    parsed,
                                    "Trakt collection",
                                    "collection_limit_reached",
                                    user=parsed.username,
                                    is_retryable=False,
                                    operation="collection",
                                    result=collection_result,
                                    account_scope="primary",
                                )
                            )
                        elif outcome.state == DeliveryState.SUCCESS:
                            record_recovery = getattr(self.notifier, "record_recovery", None)
                            if callable(record_recovery):
                                self.create_task(record_recovery("trakt", "primary", "collection"))
            elif "trakt" in selected and not collection_enabled:
                self.metrics_registry.record_collection_policy("plex_routed", "blocked", source)
                disabled_reason, _ = self.settings_mgr.get_collection_disabled_reason()
                result = {
                    "status": "skipped",
                    "reason": disabled_reason,
                    "automation": evaluation,
                    "trackers": [],
                    "skipped": {
                        tracker: {
                            "status": "skipped",
                            "reason": (
                                disabled_reason
                                if tracker == "trakt"
                                else "This tracker does not support collection ingestion."
                            ),
                        }
                        for tracker in selected
                    },
                }
            elif selected:
                result = {
                    "status": "skipped",
                    "reason": "Collection routing is currently supported only by Trakt.",
                    "automation": evaluation,
                    "trackers": [],
                    "skipped": {
                        tracker: {"status": "skipped", "reason": "This tracker does not support collection ingestion."}
                        for tracker in selected
                    },
                }
            else:
                result = {
                    "status": "skipped",
                    "reason": "Collection events require Trakt as a selected destination.",
                    "automation": evaluation,
                    "trackers": [],
                    "skipped": {},
                }
        else:
            result = {
                "status": "pending_review",
                "reason": f"No live route adapter exists for event '{event}'.",
                "automation": evaluation,
                "trackers": [],
            }
            action_taken = "pending_review"

        if not result.get("automation"):
            result["automation"] = evaluation
        threshold = self.completion_policy.decide(
            parsed.media_type,
            self._completion_progress_value(parsed),
            corroborated_plex_watched=(parsed.event == "media.scrobble" and parsed._plex_corroborated_watched),
        ).required_threshold
        profile_sync = bool(profiles) and (
            event in {"media.scrobble", "media.rate"} or (event == "media.stop" and parsed.progress >= threshold)
        )
        if not selected and not profile_sync and result.get("status") == "success":
            result["status"] = "skipped"
            result["reason"] = (
                "No selected destination handles this event; profile routes apply to completed watches and ratings."
            )
        cowatch_info = None
        if profile_sync:
            cowatch_info = {
                "synced": False,
                "scheduled": True,
                "status": "scheduled",
                "reason": f"Automation rule routed this event to {', '.join(profiles)}.",
                "target": profiles[0],
                "targets": profiles,
            }
        elif profiles:
            cowatch_info = {
                "synced": False,
                "scheduled": False,
                "status": "skipped",
                "reason": "Profile routes run only for completed watches and ratings.",
                "targets": profiles,
            }

        review_payload = (
            parsed.model_dump(exclude=REVIEW_MEDIA_EXCLUDED_FIELDS) if action_taken == "pending_review" else None
        )
        self._prepare_retry_status(result, queued_item_ids)
        sync_collection_enabled, sync_collection_detail = self._collection_threshold_snapshot()
        threshold_step = build_threshold_step(
            event=event,
            media_type=parsed.media_type,
            progress=None if playback_media.realtime_progress_skip_reason else playback_media.progress,
            threshold=threshold,
            scrobble_mode="scrobble",
            sync_collection=sync_collection_enabled,
            sync_collection_detail=sync_collection_detail,
            corroborated_plex_watched=(parsed.event == "media.scrobble" and parsed._plex_corroborated_watched),
        )
        if threshold_step:
            trace.append(threshold_step)
        delivery = self._tracker_delivery_from_result(result, action_taken)
        if result.get("queued") and "trakt" in delivery:
            delivery["trakt"] = "queued"
        if action_taken == "pending_review":
            trace.append(make_trace_step("delivery", "hold", str(result.get("reason") or "Held for review")))
        else:
            trace.append(
                build_delivery_step(
                    delivery,
                    fallback_status="skip" if result.get("status") == "skipped" else "pass",
                    fallback_detail=str(result.get("reason") or ""),
                )
            )
        self._publish_trace(trace)
        event_id = self.log_event(
            parsed,
            action_taken,
            result,
            cowatch_status=cowatch_info,
            rule_evaluation=evaluation,
            review_payload=review_payload,
            review_evidence=ReviewEvidence.capture(parsed, endpoint_name) if review_payload else None,
            decision_trace=trace,
        )
        if action_taken != "pending_review":
            self.update_event_tracker_delivery(event_id, delivery, result)
        self._defer_plex_tracker_start(started_session, playback_media, active_client, event_id, selected)
        self._attach_retries(queued_item_ids, event_id)
        simkl_linked = True
        if prepared_simkl is not None:
            simkl_linked = self.queue_mgr.attach_prepared_simkl_completion(prepared_simkl, event_id)
        elif simkl_retry is not None:
            self.queue_mgr.attach_event([simkl_retry.item_id], event_id)
        if simkl_retry is not None and simkl_linked:
            self.record_queue_delivery(
                event_id, simkl_retry.event_type, simkl_retry.item_id, simkl_retry.state, simkl_retry.reason, 1
            )
        completion_media = parsed if completion.eligible and event in {"media.scrobble", "media.stop"} else None
        if profile_sync:
            profile_trackers = selected
            if not requested_trackers:
                profile_trackers = [
                    tracker
                    for tracker in ("trakt", "simkl", "anilist", "mal")
                    if self.settings_mgr.is_tracker_enabled(tracker)
                ]
            self._schedule_delivery(
                self.execute_cowatch_sync_for_event(
                    parsed,
                    action_taken,
                    profiles,
                    event_id,
                    selected_trackers=profile_trackers,
                    source_service=source_service,
                ),
                completion=completion_media,
            )
        is_sync_trigger = event == "media.scrobble" or (event == "media.stop" and parsed.progress >= threshold)
        if not released_rejection and action_taken in {"mark_watched", "scrobble_stop", "rate"}:
            self.create_task(self.notifier.dispatch(parsed, action_taken))
        if (
            not released_rejection
            and not result.get("suppressed")
            and result.get("status") != "skipped"
            and is_sync_trigger
            and action_taken in {"mark_watched", "scrobble_stop"}
            and self.on_media_completed is not None
            and self.multi_tracker.eligibility.live_viewing(parsed).eligible
        ):
            self.create_task(self.on_media_completed(parsed))
        if is_sync_trigger and self.settings_mgr.is_multi_server_mirroring_enabled():
            source_server = self._mirror_source_server(endpoint_name)
            self._schedule_delivery(
                self.record_mirror_delivery(
                    event_id,
                    self.reverse_sync_mgr.mirror_watched_status(parsed, source_server=source_server),
                ),
                completion=completion_media,
            )
        self._record_request(endpoint_name, 200)
        return {
            "status": result.get("status", "success"),
            "event_id": event_id,
            "action": action_taken,
            "result": result,
            "rule": evaluation.get("matched_rule"),
        }

    def _resume_delivery_media(self, media: ParsedMedia) -> ParsedMedia:
        """Recover measured progress for a tracker start without changing the dashboard estimate."""
        if media.event == "media.resume" and (media.view_offset_ms is None or not media.duration_ms):
            return self.playback_mgr.recover_progress(media)
        return media

    async def process_media_event(
        self,
        parsed: ParsedMedia,
        endpoint_name: str = "webhook",
        skip_automation_rules: bool = False,
    ) -> dict[str, Any]:
        incoming = parsed
        if parsed.event in {"media.stop", "media.scrobble", "media.pause"} and (
            parsed.view_offset_ms is None or not parsed.duration_ms
        ):
            parsed = self.playback_mgr.recover_progress(
                parsed,
                require_new_evidence=parsed.event == "media.pause",
                max_offset_age=PLEX_COMPLETION_OFFSET_MAX_AGE
                if parsed._live_webhook and endpoint_name == "webhook"
                else None,
            )
        queued_item_ids: list[int] = []
        queue_username = parsed.username
        source_service = "standalone" if endpoint_name == "api_scrobble" else None
        source_label = normalize_source_label(parsed.server_type, endpoint_name)

        def enqueue_for_event(
            event_type: str,
            payload: dict[str, Any],
            error: str = "",
            *,
            response: Any = None,
            interrupted: bool = False,
            attempted: bool = True,
        ) -> int:
            item_id = self._enqueue_retry(
                event_type,
                payload,
                error,
                queue_username,
                response=response,
                interrupted=interrupted,
                attempted=attempted,
                media=parsed,
                source_service=source_service,
                live_completion=(
                    parsed.event == "media.scrobble"
                    or (
                        parsed.event in {"media.pause", "media.stop"}
                        and self.completion_policy.decide(
                            parsed.media_type, self._completion_progress_value(parsed)
                        ).eligible
                    )
                ),
            )
            queued_item_ids.append(item_id)
            return item_id

        # Scoped keys prevent native IDs and provider IDs from colliding.
        # HTTP ingestion checks observation admission before calling here, while
        # direct processor echo guards drop echoed writes ahead of media policy.
        for scoped_key, identifier in echo_keys(parsed.server_type, parsed.rating_key, parsed.ids):
            if self.loop_prevention.is_ignored(scoped_key) or self.loop_prevention.is_ignored(identifier):
                self._publish_trace(
                    [
                        make_trace_step("auth", "pass"),
                        make_trace_step("server_enabled", "pass", source_label),
                        make_trace_step("loop_prevention", "skip", "Suppressed echo from recent sync"),
                    ]
                )
                self._record_request(endpoint_name, 200)
                return {"status": "ignored", "reason": "loop_prevention", "key": identifier}

        # Existing filters remain the first gate before the ordered automation policy.
        eligibility = self.multi_tracker.eligibility
        if is_viewing_observation(parsed.event) and eligibility.observation_guard_enabled:
            if not eligibility.admits_observation(parsed, endpoint_name):
                self._record_request(endpoint_name, 200)
                return {"status": "ignored", "reason": OBSERVATION_EXCLUDED_REASON}
        else:
            allowed, bypass_reason = self.settings_mgr.is_media_allowed(parsed)
            if not allowed:
                self.logger.info(
                    f"Rules filter: bypassing event '{parsed.event}' for '{parsed.title}' ({bypass_reason})"
                )
                bypass_trace = build_base_trace(
                    source=source_label,
                    media_filter_status="skip",
                    media_filter_detail=bypass_reason,
                    include_incognito=False,
                )
                bypass_trace.append(make_trace_step("delivery", "skip", bypass_reason))
                self._publish_trace(bypass_trace)
                self._record_request(endpoint_name, 200)
                self.log_event(
                    parsed, "bypassed", {"reason": bypass_reason, "trackers": []}, decision_trace=bypass_trace
                )
                return {"status": "ignored", "reason": bypass_reason}

        trace = build_base_trace(source=source_label)
        applied_override_legacy: dict[str, Any] | None = None
        if self.match_override_mgr is not None:
            parsed, applied_override_legacy = self.match_override_mgr.apply_to_media(parsed, record_hit=False)
            if applied_override_legacy is not None and self.multi_tracker.eligibility.live_viewing(parsed).eligible:
                self.match_override_mgr.record_hit(str(applied_override_legacy["id"]))
                trace.append(
                    make_trace_step(
                        "match_override",
                        "pass",
                        f"Applied catalog override {str(applied_override_legacy.get('id') or '')[:8]}",
                    )
                )
        if self.identity_resolver is not None and (
            applied_override_legacy is not None or self.multi_tracker.eligibility.live_viewing(parsed).eligible
        ):
            parsed = await self.identity_resolver.resolve(parsed, override_applied=applied_override_legacy is not None)
        trace_plex_progress = (
            endpoint_name == "webhook"
            and incoming.server_type == "plex"
            and incoming._live_webhook
            and incoming.event in PLEX_ORDERED_EVENTS
        )
        viewing_ref, previous = (
            self.playback_mgr.viewing_progress_context(incoming) if trace_plex_progress else (None, None)
        )
        received = measured_progress(incoming.view_offset_ms, incoming.duration_ms)
        cache_freshness = None
        if previous is not None:
            if previous.age_seconds is None:
                cache_freshness = "unknown"
            else:
                cache_freshness = "fresh" if previous.age_seconds <= PLEX_COMPLETION_OFFSET_MAX_AGE else "stale"

        def plex_progress_step(
            *,
            withheld: str | None = None,
            refreshed_from_plex: bool = False,
        ) -> dict[str, str] | None:
            if not trace_plex_progress:
                return None
            accepted = None if withheld else measured_progress(parsed.view_offset_ms, parsed.duration_ms)
            source = "none"
            if withheld:
                reason = withheld
            elif parsed._plex_corroborated_watched:
                reason = "corroborated_watched"
                source = "plex_metadata"
            elif refreshed_from_plex:
                reason = "terminal_recheck" if incoming._plex_terminal_retry_deadline is not None else "terminal_lookup"
                source = "plex_poll"
            elif accepted is not None:
                if received is not None:
                    reason, source = "measured_progress", "webhook"
                elif incoming.view_offset_ms is None:
                    reason, source = "cached_progress", "session_cache"
                else:
                    reason, source = "cached_duration", "webhook"
            elif incoming._playback_offset_rejected:
                reason = "invalid_offset"
            elif previous is not None and incoming.duration_ms and incoming.duration_ms != previous.duration_ms:
                reason = "runtime_mismatch"
            elif cache_freshness == "stale":
                reason = "stale_cache"
            else:
                reason = "missing_duration" if not parsed.duration_ms else "missing_offset"
            status = (
                "hold"
                if reason == "waiting_for_plex"
                else "pass"
                if accepted is not None or reason == "corroborated_watched"
                else "skip"
            )
            step = build_progress_step(
                status=status,
                reason=reason,
                source=source,
                incoming=received,
                accepted=accepted,
                previous=previous.progress if previous is not None else None,
                previous_age=previous.age_seconds if previous is not None else None,
                previous_source=previous.source if previous is not None else None,
                cache_freshness=cache_freshness,
            )
            step["event"] = incoming.event
            if viewing_ref is not None and withheld not in {"playback_closed", "playback_superseded"}:
                step["viewing_ref"] = viewing_ref
            return step

        if self.playback_mgr.is_closed_plex_transition(parsed) and (
            parsed.event != "media.stop"
            or parsed._playback_offset_recovered
            or not self.completion_policy.decide(parsed.media_type, parsed.progress).eligible
        ):
            if progress_step := plex_progress_step(withheld="playback_closed"):
                trace.append(progress_step)
            trace.append(make_trace_step("threshold", "skip", "Plex playback already ended on this player"))
            self._publish_trace(trace)
            self._record_request(endpoint_name, 200)
            return {"status": "ignored", "reason": "playback_already_closed"}
        rule_event = self._automation_rule_event(parsed, endpoint_name)
        rule_evaluation = (
            {"decision": "allow", "reason": "Approved by an administrator.", "matched_rule": None, "conflicts": []}
            if skip_automation_rules
            else self.automation_rules_mgr.evaluate(rule_event)
        )
        allowed = rule_evaluation.get("decision", "allow") in {"allow", "route"}
        if allowed and self.playback_mgr.plex_receipt_is_superseded(parsed):
            if progress_step := plex_progress_step(withheld="playback_superseded"):
                trace.append(progress_step)
            trace.append(make_trace_step("session", "skip", "A newer Plex transition was already accepted"))
            self._publish_trace(trace)
            self._record_request(endpoint_name, 200)
            return {"status": "ignored", "reason": "playback_event_superseded"}
        if (
            allowed
            and trace_plex_progress
            and parsed.event in {"media.stop", "media.scrobble"}
            and parsed.view_offset_ms is None
        ):
            self.playback_mgr.observe_deferred_completion(parsed)
        refreshed_from_plex = False
        if (
            self.refresh_plex_terminal_progress is not None
            and trace_plex_progress
            and parsed.event in {"media.stop", "media.scrobble", "media.pause"}
            and (parsed.view_offset_ms is None or not parsed.duration_ms)
            and not parsed._playback_offset_rejected
            and allowed
        ):
            lookup = await self.refresh_plex_terminal_progress(parsed)
            refreshed = lookup.media
            if not eligibility.admits_observation(refreshed if refreshed is not None else parsed, endpoint_name):
                self._record_request(endpoint_name, 200)
                return {"status": "ignored", "reason": OBSERVATION_EXCLUDED_REASON}
            if refreshed is None:
                if progress_step := plex_progress_step(withheld="playback_changed"):
                    trace.append(progress_step)
                trace.append(make_trace_step("threshold", "skip", "Playback changed during the Plex lookup"))
                self._publish_trace(trace)
                self._record_request(endpoint_name, 200)
                return {"status": "ignored", "reason": "playback_no_longer_current"}
            if lookup.pending:
                if progress_step := plex_progress_step(withheld="waiting_for_plex"):
                    trace.append(progress_step)
                trace.append(make_trace_step("threshold", "hold", "Waiting for measured Plex playback progress"))
                self._publish_trace(trace)
                self._record_request(endpoint_name, 200)
                return {
                    "status": "deferred",
                    "reason": "playback_progress_pending",
                    "progress": parsed.progress,
                    "threshold": self.settings_mgr.get_effective_threshold(parsed.media_type),
                }
            parsed = refreshed
            refreshed_from_plex = (
                measured_progress(parsed.view_offset_ms, parsed.duration_ms) is not None
                or parsed._plex_corroborated_watched
            )
            if not skip_automation_rules:
                rule_evaluation = self.automation_rules_mgr.evaluate(rule_event)
        decision = rule_evaluation.get("decision", "allow")
        progress_step = plex_progress_step(refreshed_from_plex=refreshed_from_plex)
        if decision == "route":
            return await self.execute_automation_route(
                parsed, rule_evaluation, endpoint_name, progress_step=progress_step
            )
        if progress_step is not None:
            trace.append(progress_step)
        trace.append(build_automation_rule_step(rule_evaluation))
        if decision in {"suppress", "review"}:
            if decision == "suppress":
                action = "suppressed"
                status = "ignored"
                reason = rule_evaluation["reason"]
            else:
                action = "pending_review"
                status = "pending_review"
                reason = rule_evaluation["reason"]
            trace.append(
                make_trace_step(
                    "delivery",
                    "hold" if decision == "review" else "skip",
                    reason,
                )
            )
            self._publish_trace(trace)
            review_payload = parsed.model_dump(exclude=REVIEW_MEDIA_EXCLUDED_FIELDS) if decision == "review" else None
            event_id = self.log_event(
                parsed,
                action,
                {"status": status, "reason": reason, "trackers": []},
                rule_evaluation=rule_evaluation,
                review_payload=review_payload,
                review_evidence=ReviewEvidence.capture(parsed, endpoint_name) if review_payload else None,
                decision_trace=trace,
            )
            self._record_request(endpoint_name, 200)
            return {
                "status": status,
                "event_id": event_id,
                "reason": reason,
                "rule": rule_evaluation.get("matched_rule"),
            }

        try:
            active_client = self.user_mgr.get_client(parsed.username)
        except ValueError:
            active_client = self.trakt
        if not active_client.is_authenticated():
            active_client = self.trakt
            queue_username = "default"
        if active_client is self.trakt:
            queue_username = "default"

        states = self.multi_tracker.tracker_states(active_client)
        secondary_destination = (
            any(states[tracker] == "active" for tracker in ("simkl", "anilist", "mal"))
            or (parsed.media_type == "movie" and states["letterboxd"] == "active")
            or (parsed.event == "media.rate" and states["tmdb"] == "active")
        )
        if (
            self.settings_mgr.is_tracker_enabled("trakt")
            and states["trakt"] == "unconfigured"
            and not secondary_destination
        ):
            self.logger.warning(
                (
                    "Trakt is not authenticated for user '"
                    f"{parsed.username}"
                    "' or default! Run 'python auth.py' or visit /aut"
                    "h to authorize."
                )
            )
            trace.append(make_trace_step("delivery", "fail", "Trakt not authenticated"))
            self._publish_trace(trace)
            self._record_request(endpoint_name, 200)
            return {"status": "error", "message": "Trakt not authenticated"}

        event = parsed.event
        scrobble_payload = parsed.to_trakt_scrobble_payload()
        result: dict[str, Any] = {}
        action_taken = "none"
        # A paused session snapshot supplies the resume position for the realtime request.
        # Completion on pause still requires evidence from the webhook path.
        pause_recovered_from_plex = event == "media.pause" and refreshed_from_plex
        completion = self.completion_policy.decide(
            parsed.media_type,
            None if pause_recovered_from_plex else self._completion_progress_value(parsed),
            corroborated_plex_watched=(parsed.event == "media.scrobble" and parsed._plex_corroborated_watched),
        )
        threshold = completion.required_threshold

        completion_event_type = "scrobble_stop" if completion.uses_native_stop else "sync_history"
        rejected_completion: int | None = None
        completed_writes: set[str] = set()

        def skip_trakt(delivery_media: ParsedMedia, capability: str) -> dict[str, Any] | None:
            if (skipped := self._trakt_skip(delivery_media, capability)) is not None:
                return skipped
            if states["trakt"] == "unconfigured":
                return {"status": "skipped", "reason": "Trakt is not authenticated.", "trackers": []}
            return None

        async def send_trakt_write(
            event_type: str, capability: str, payload: dict[str, Any], *, delivery_media: ParsedMedia = parsed
        ) -> dict[str, Any]:
            skipped = skip_trakt(delivery_media, capability)
            if skipped is not None:
                completed_writes.add(event_type)
                return skipped
            if capability == "realtime_playback" and (reason := delivery_media.realtime_progress_skip_reason):
                completed_writes.add(event_type)
                return {"status": "skipped", "reason": reason}
            response: dict[str, Any] = await self.multi_tracker.eligibility.send(
                delivery_media, "trakt", capability, getattr(active_client, event_type)(payload)
            )
            completed_writes.add(event_type)
            return response

        prepared_simkl = None

        async def send_completion() -> dict[str, Any]:
            nonlocal prepared_simkl, rejected_completion
            watched_at = self.now(timezone.utc).isoformat()
            prepared_simkl = self._prepare_simkl_completion(
                parsed,
                native_stop=event != "media.scrobble" and completion.uses_native_stop,
                watched_at=watched_at,
                source_service=source_service,
            )
            skipped = skip_trakt(parsed, "history")
            if skipped is not None:
                return skipped
            completion_payload = (
                scrobble_payload
                if completion.uses_native_stop
                else parsed.to_trakt_history_payload(watched_at=watched_at)
            )

            def remember_interruption(item: LiveCompletionRetry) -> None:
                queued_item_ids.append(item.item_id)
                self.metrics_registry.record_scrobble(parsed.media_type, "failed")

            async def send_reserved() -> dict[str, Any]:
                nonlocal rejected_completion
                if (blocked := blocked_media_send()) is not None:
                    return blocked
                with self.queue_mgr.reserve_live_completion(
                    completion_event_type,
                    completion_payload,
                    parsed,
                    username=queue_username,
                    source_service=source_service,
                    watched_at=watched_at,
                    on_interrupted=remember_interruption,
                ) as item_id:
                    response: dict[str, Any] = await getattr(active_client, completion_event_type)(completion_payload)
                    if completion_event_type == "sync_history":
                        response = trakt_history_result(response)
                    retry = self.queue_mgr.finish_live_completion(
                        completion_event_type, item_id, response, retain_rejection=True
                    )
                    if retry is not None:
                        if self._definitely_rejected_completion(response):
                            rejected_completion = retry.item_id
                        else:
                            queued_item_ids.append(retry.item_id)
                    state = retry.state if retry is not None else normalize_result(response).state
                    self.metrics_registry.record_scrobble(parsed.media_type, state)
                    if state == "success":
                        record_recovery = getattr(self.notifier, "record_recovery", None)
                        if callable(record_recovery):
                            scope = "primary" if queue_username == "default" else opaque_account_scope(queue_username)
                            self.create_task(record_recovery("trakt", scope, "watch_history"))
                    return response

            with self.playback_mgr.completion_delivery(parsed):
                return await self.multi_tracker.eligibility.send(parsed, "trakt", "history", send_reserved())

        try:
            session_cowatch_override: str | None = None
            playback_media = parsed
            started_session = None
            if event == "library.new":
                source = str(self.settings_mgr.get_sync_collection_info().get("source") or "unknown")
                if not self.settings_mgr.is_sync_collection_enabled():
                    self.metrics_registry.record_collection_policy("plex_library_new", "blocked", source)
                    reason, trace_detail = self.settings_mgr.get_collection_disabled_reason()
                    threshold_step = build_threshold_step(
                        event=event,
                        media_type=parsed.media_type,
                        progress=parsed.progress,
                        threshold=threshold,
                        sync_collection=False,
                        sync_collection_detail=trace_detail,
                    )
                    if threshold_step:
                        trace.append(threshold_step)
                    self._publish_trace(trace)
                    self._record_request(endpoint_name, 200)
                    return {"status": "ignored", "reason": reason}

                action_taken = "collection"
                self.logger.info(f"Adding new media to Trakt collection: {parsed.title}")
                col_payload = parsed.to_trakt_collection_payload()
                result = await send_trakt_write("sync_collection", "collection", col_payload)
                collection_skipped = result.get("status") == "skipped" or result.get("send_blocked") is True
                if collection_skipped:
                    if (
                        result.get("code") == "collection_disabled"
                        or not self.settings_mgr.is_sync_collection_enabled()
                    ):
                        self.metrics_registry.record_collection_policy("plex_library_new", "blocked", source)
                else:
                    if not result.get("suppressed"):
                        self.metrics_registry.record_collection_policy("plex_library_new", "attempted", source)
                temporary_error = (not collection_skipped) and self.is_temporary_error(result)
                if (
                    temporary_error
                    and self.settings_mgr.is_sync_collection_enabled()
                    and not result.get("retry_blocked")
                ):
                    enqueue_for_event("sync_collection", col_payload, error=str(result.get("error", "")))
                    result["queued"] = True
                    self.metrics_registry.record_collection(parsed.media_type, "queued")
                    self.scrobble_stats["collections"] = self.scrobble_stats.get("collections", 0) + 1
                elif not collection_skipped:
                    outcome = delivery_outcome(result)
                    self.metrics_registry.record_collection(parsed.media_type, outcome.legacy_state)
                    result["status"] = outcome.legacy_state
                    if outcome.state in (DeliveryState.SUCCESS, DeliveryState.RETRY_PENDING):
                        self.scrobble_stats["collections"] = self.scrobble_stats.get("collections", 0) + 1
                    if outcome.category == "collection_limit_reached":
                        self.create_task(
                            self.notifier.send_failure_alert(
                                parsed,
                                "Trakt collection",
                                "collection_limit_reached",
                                user=parsed.username,
                                is_retryable=False,
                                operation="collection",
                                result=result,
                                account_scope="primary",
                            )
                        )
                    elif outcome.state == DeliveryState.SUCCESS:
                        record_recovery = getattr(self.notifier, "record_recovery", None)
                        if callable(record_recovery):
                            self.create_task(record_recovery("trakt", "primary", "collection"))

                self._prepare_retry_status(result, queued_item_ids)
                col_threshold = build_threshold_step(
                    event=event,
                    media_type=parsed.media_type,
                    progress=parsed.progress,
                    threshold=threshold,
                    sync_collection=True,
                )
                if col_threshold:
                    trace.append(col_threshold)
                trace.append(build_delivery_step(self._tracker_delivery_from_result(result, action_taken)))
                self._publish_trace(trace)
                event_id = self.log_event(
                    parsed, action_taken, result, rule_evaluation=rule_evaluation, decision_trace=trace
                )
                self._attach_retries(queued_item_ids, event_id)
                if (
                    self.settings_mgr.is_collection_notification_enabled()
                    and not collection_skipped
                    and delivery_outcome(result).state in (DeliveryState.SUCCESS, DeliveryState.RETRY_PENDING)
                ):
                    self.create_task(self.notifier.dispatch(parsed, "collection"))
                self._record_request(endpoint_name, 200)
                root_status = "queued" if result.get("queued") else delivery_outcome(result).legacy_state
                return {"status": root_status, "event": "library.new", "action": "collection", "result": result}

            elif event == "media.scrobble":
                ends_playback = self._completion_ends_playback(parsed)
                if not completion.eligible:
                    if ends_playback:
                        finished = self.playback_mgr.stop_playback(parsed)
                        if not (finished and finished.get("scrobbled")):
                            self.create_task(
                                self.execute_multi_tracker_dispatch(
                                    parsed, "playback_stopped", "media.stop", parsed.progress
                                )
                            )
                    else:
                        self.playback_mgr.observe_deferred_completion(parsed)
                    if completion.progress is None:
                        self.logger.info(
                            "Completion deferred: %s; source %s, event %s, progress unavailable, required %.1f%%; "
                            "This operation did not dispatch watched history.",
                            sanitize_credentials(parsed.title),
                            source_label,
                            event,
                            threshold,
                        )
                    else:
                        self.logger.info(
                            "Completion deferred: %s; source %s, event %s, progress %.1f%%, required %.1f%%; "
                            "This operation did not dispatch watched history.",
                            sanitize_credentials(parsed.title),
                            source_label,
                            event,
                            parsed.progress,
                            threshold,
                        )
                    threshold_step = build_threshold_step(
                        event=event,
                        media_type=parsed.media_type,
                        progress=None if parsed.realtime_progress_skip_reason else parsed.progress,
                        threshold=threshold,
                        already_scrobbled=False,
                        corroborated_plex_watched=(
                            parsed.event == "media.scrobble" and parsed._plex_corroborated_watched
                        ),
                    )
                    if threshold_step:
                        trace.append(threshold_step)
                    self._publish_trace(trace)
                    self._record_request(endpoint_name, 200)
                    return {
                        "status": "deferred",
                        "reason": "below_completion_threshold",
                        "progress": parsed.progress,
                        "threshold": threshold,
                    }
                session_cowatch_override = self.playback_mgr.get_cowatch_override(parsed)
                already_recorded = self.playback_mgr.is_scrobbled(parsed)
                if ends_playback:
                    finished = self.playback_mgr.stop_playback(parsed)
                    if finished:
                        session_cowatch_override = session_cowatch_override or finished.get("cowatch_override")
                        already_recorded = already_recorded or bool(finished.get("scrobbled"))
                if already_recorded:
                    return self._already_recorded(trace, endpoint_name, media=parsed)
                if not self.playback_mgr.claim_completion(parsed):
                    return self._already_recorded(trace, endpoint_name, media=parsed)
                if not ends_playback and self.multi_tracker.eligibility.live_viewing(parsed).eligible:
                    self.playback_mgr.mark_scrobbled(parsed)
                action_taken = "mark_watched"
                delivery = await send_completion()
                skipped = {"status": "skipped", "reason": "Completion uses one tracker operation."}
                result = {
                    "status": normalize_result(delivery).state,
                    "scrobble": delivery if completion.uses_native_stop else skipped,
                    "history": skipped if completion.uses_native_stop else delivery,
                }
                resolved_trakt = self.trakt if queue_username == "default" else self.user_mgr.get_client(queue_username)
                self._log_trakt_delivery(
                    "watch-mark",
                    parsed.title,
                    scope="primary" if queue_username == "default" else "partner",
                    account=parsed.username,
                    result=delivery,
                    client=resolved_trakt,
                )

                if rejected_completion is None and self.multi_tracker.eligibility.live_viewing(parsed).eligible:
                    self.record_watch_stat(parsed)

            elif event == "media.rate":
                action_taken = "rate"
                rating_val = parsed.rating or 10
                rating_payload = parsed.to_trakt_rating_payload()
                result = trakt_rating_result(await send_trakt_write("sync_ratings", "ratings", rating_payload))
                if self.is_temporary_error(result):
                    enqueue_for_event("sync_ratings", rating_payload, error=str(result.get("error", "")))
                    result["queued"] = True
                    self.metrics_registry.record_rating("queued")
                elif result.get("status") != "skipped":
                    rating_outcome = delivery_outcome(result)
                    self.metrics_registry.record_rating(rating_outcome.legacy_state)
                    if rating_outcome.state == DeliveryState.SUCCESS:
                        record_recovery = getattr(self.notifier, "record_recovery", None)
                        if callable(record_recovery):
                            scope = "primary" if queue_username == "default" else opaque_account_scope(queue_username)
                            self.create_task(record_recovery("trakt", scope, "rating"))
                resolved_trakt = self.trakt if queue_username == "default" else self.user_mgr.get_client(queue_username)
                self._log_trakt_delivery(
                    "rating",
                    f"{parsed.title} -> {rating_val}/10",
                    scope="primary" if queue_username == "default" else "partner",
                    account=parsed.username,
                    result=result,
                    client=resolved_trakt,
                )
                self.scrobble_stats["ratings"] += 1

            elif self.settings_mgr.get_scrobble_mode() == "scrobble":
                if event in ("media.play", "media.resume"):
                    action_taken = "scrobble_start"
                    if self.playback_mgr.is_scrobbled(parsed) or self.playback_mgr.is_completion_in_flight(parsed):
                        return self._already_recorded(trace, endpoint_name, media=parsed)
                    if self.playback_mgr.suppress_duplicate_transition(parsed, "playing"):
                        return self._duplicate_transition(trace, endpoint_name)
                    playback_media = self._resume_delivery_media(parsed)
                    if event == "media.play":
                        self.playback_mgr.clear_completion_claim(parsed)
                    started_session = self._update_traced_playback(parsed, "playing", progress_step)
                    playback_media._plex_viewing_generation = parsed._plex_viewing_generation
                    if started_session["scrobbled"]:
                        return self._already_recorded(trace, endpoint_name, media=parsed)
                    if playback_media.realtime_progress_skip_reason is None:
                        self.logger.info(f"Scrobble start: {parsed.title} ({playback_media.progress:.1f}%)")
                    result = await send_trakt_write(
                        "scrobble_start",
                        "realtime_playback",
                        playback_media.to_trakt_scrobble_payload(),
                        delivery_media=playback_media,
                    )
                elif event == "media.pause":
                    if self.playback_mgr.suppress_duplicate_transition(parsed, "paused") and (
                        not completion.eligible or self.playback_mgr.is_scrobbled(parsed)
                    ):
                        return self._duplicate_transition(trace, endpoint_name)
                    if self._update_traced_playback(parsed, "paused", progress_step)["scrobbled"]:
                        return self._already_recorded(trace, endpoint_name, media=parsed)
                    if completion.eligible:
                        if not self.playback_mgr.claim_completion(parsed):
                            return self._already_recorded(trace, endpoint_name, media=parsed)
                        action_taken = "scrobble_stop"
                        self.logger.info(
                            (
                                "Scrobble stop (paused past threshold "
                                f"{threshold}"
                                "%): "
                                f"{parsed.title}"
                                " ("
                                f"{parsed.progress:.1f}"
                                "%)"
                            )
                        )
                        if self.multi_tracker.eligibility.live_viewing(parsed).eligible:
                            self.playback_mgr.mark_scrobbled(parsed)
                        result = await send_completion()
                        if rejected_completion is None and self.multi_tracker.eligibility.live_viewing(parsed).eligible:
                            self.record_watch_stat(parsed)
                    else:
                        action_taken = "scrobble_pause"
                        if parsed.realtime_progress_skip_reason is None:
                            self.logger.info(f"Scrobble pause: {parsed.title} ({parsed.progress:.1f}%)")
                        result = await send_trakt_write("scrobble_pause", "realtime_playback", scrobble_payload)
                elif event == "media.stop":
                    session_cowatch_override = self.playback_mgr.get_cowatch_override(parsed)
                    if completion.eligible and not self.playback_mgr.claim_completion(parsed):
                        self.playback_mgr.stop_playback(parsed)
                        return self._already_recorded(trace, endpoint_name, media=parsed)
                    finished = self.playback_mgr.stop_playback(parsed)
                    if finished and finished.get("cowatch_override") and not session_cowatch_override:
                        session_cowatch_override = finished.get("cowatch_override")
                    if finished and finished.get("scrobbled"):
                        return self._already_recorded(trace, endpoint_name, media=parsed)
                    if completion.eligible:
                        action_taken = "scrobble_stop"
                        self.logger.info(
                            (
                                "Scrobble stop (watched past threshold "
                                f"{threshold}"
                                "%): "
                                f"{parsed.title}"
                                " ("
                                f"{parsed.progress:.1f}"
                                "%)"
                            )
                        )
                        result = await send_completion()
                        if rejected_completion is None and self.multi_tracker.eligibility.live_viewing(parsed).eligible:
                            self.record_watch_stat(parsed)
                    else:
                        action_taken = "playback_stopped"
                        if parsed.realtime_progress_skip_reason is None:
                            self.logger.info(
                                "Playback stopped below threshold %s%%: %s (%.1f%%)",
                                threshold,
                                parsed.title,
                                parsed.progress,
                            )
                        if completion.native_stop_would_complete_early(scrobble_payload["progress"]):
                            result = {
                                "status": "skipped",
                                "reason": "Trakt may mark playback watched at 80%; stop was withheld.",
                            }
                        else:
                            result = await send_trakt_write("scrobble_stop", "realtime_playback", scrobble_payload)
                else:
                    action_taken = f"skipped_{event}"
            else:
                action_taken = f"skipped_{event}"

            if action_taken == "none" or action_taken.startswith("skipped_"):
                skip_step = build_threshold_step(
                    event=event,
                    media_type=parsed.media_type,
                    progress=parsed.progress,
                    threshold=threshold,
                    scrobble_mode=self.settings_mgr.get_scrobble_mode(),
                )
                if skip_step:
                    trace.append(skip_step)
                self._publish_trace(trace)
                self._record_request(endpoint_name, 200)
                return {
                    "status": "ignored",
                    "event": event,
                    "action": action_taken,
                    "reason": f"Event '{event}' is not a scrobble playback trigger",
                }

            if event not in ("media.scrobble", "media.stop"):
                session_cowatch_override = self.playback_mgr.get_cowatch_override(parsed)
            eligible, reason = self.cowatch_mgr.check_cowatch_eligibility(
                parsed, session_override=session_cowatch_override
            )
            targets = self.cowatch_mgr.resolve_targets(parsed, session_override=session_cowatch_override)
            is_sync_trigger = event == "media.scrobble" or (action_taken == "scrobble_stop" and completion.eligible)
            cowatch_info = None
            cowatch_targets_to_sync: list[str] = []

            if is_sync_trigger:
                if targets or eligible:
                    cowatch_targets_to_sync = targets or (
                        [self.config.CO_WATCH_USER] if eligible and self.config.CO_WATCH_USER else []
                    )
                    primary_target = (
                        cowatch_targets_to_sync[0] if cowatch_targets_to_sync else self.config.CO_WATCH_USER
                    )
                    target_str = (
                        ", ".join(cowatch_targets_to_sync) if len(cowatch_targets_to_sync) > 1 else primary_target
                    )
                    sync_reason = f"Household routing to {target_str}" if len(cowatch_targets_to_sync) > 1 else reason
                    cowatch_info = {
                        "synced": False,
                        "scheduled": True,
                        "status": "scheduled",
                        "reason": sync_reason,
                        "target": primary_target,
                        "targets": cowatch_targets_to_sync,
                    }
                else:
                    cowatch_info = {
                        "synced": False,
                        "scheduled": False,
                        "status": "skipped",
                        "reason": reason,
                        "target": self.config.CO_WATCH_USER,
                        "targets": [],
                    }
            elif eligible or targets:
                primary_target = targets[0] if targets else self.config.CO_WATCH_USER
                cowatch_info = {
                    "synced": False,
                    "in_list": True,
                    "reason": reason,
                    "target": primary_target,
                    "targets": targets,
                }

            released_rejection = False
            if rejected_completion is not None:
                # Keep the source claim if another destination can write the watch.
                # Recover only Trakt via its own queue item in that case.
                if (
                    cowatch_targets_to_sync
                    or self.settings_mgr.is_multi_server_mirroring_enabled()
                    or self._has_secondary_completion_destination(parsed)
                ):
                    queued_item_ids.append(rejected_completion)
                    if self.multi_tracker.eligibility.live_viewing(parsed).eligible:
                        self.record_watch_stat(parsed)
                else:
                    # Keep definite identity rejections in the queue for Fix Match repair;
                    # still release the playback claim so a later valid completion can succeed.
                    if is_definite_identity_rejection(delivery):
                        queued_item_ids.append(rejected_completion)
                    else:
                        self.queue_mgr.discard_item(rejected_completion)
                    self.playback_mgr.release_rejected_completion(parsed)
                    released_rejection = True

            if states["trakt"] != "active":
                result.setdefault("trackers", [])
            self._prepare_retry_status(result, queued_item_ids)
            sync_collection_enabled, sync_collection_detail = self._collection_threshold_snapshot()
            threshold_step = build_threshold_step(
                event=event,
                media_type=parsed.media_type,
                progress=self._completion_progress_value(playback_media),
                threshold=threshold,
                scrobble_mode=self.settings_mgr.get_scrobble_mode(),
                sync_collection=sync_collection_enabled,
                sync_collection_detail=sync_collection_detail,
                corroborated_plex_watched=(parsed.event == "media.scrobble" and parsed._plex_corroborated_watched),
            )
            if pause_recovered_from_plex and self.settings_mgr.get_scrobble_mode() == "scrobble":
                threshold_step = make_trace_step("threshold", "pass", "Plex session position used for realtime pause")
            if threshold_step:
                trace.append(threshold_step)
            initial_delivery = self._tracker_delivery_from_result(result, action_taken)
            if result.get("queued") and "trakt" in initial_delivery:
                initial_delivery["trakt"] = "queued"
            trace.append(build_delivery_step(initial_delivery))
            self._publish_trace(trace)
            event_id = self.log_event(
                parsed,
                action_taken,
                result,
                cowatch_status=cowatch_info,
                rule_evaluation=rule_evaluation,
                decision_trace=trace,
            )
            self._attach_retries(queued_item_ids, event_id)
            self._defer_plex_tracker_start(
                started_session,
                playback_media,
                active_client,
                event_id,
                ("trakt", "simkl"),
                skip_automation_rules=skip_automation_rules,
            )
            if prepared_simkl is not None:
                self.queue_mgr.attach_prepared_simkl_completion(prepared_simkl, event_id)

            completion_media = parsed if is_sync_trigger else None
            if cowatch_targets_to_sync:
                self._schedule_delivery(
                    self.execute_cowatch_sync_for_event(
                        parsed,
                        action_taken,
                        cowatch_targets_to_sync,
                        event_id,
                        revalidate_targets=True,
                        source_service=source_service,
                        session_override=session_cowatch_override,
                    ),
                    completion=completion_media,
                )

            if not released_rejection and action_taken in ("mark_watched", "scrobble_stop", "rate"):
                partner_target = (
                    (", ".join(cowatch_targets_to_sync) if cowatch_targets_to_sync else None)
                    if (cowatch_info and cowatch_info.get("scheduled"))
                    else None
                )
                self.create_task(self.notifier.dispatch(parsed, action_taken, cowatch_partner=partner_target))
            if (
                not released_rejection
                and not result.get("suppressed")
                and result.get("status") != "skipped"
                and is_sync_trigger
                and action_taken in ("mark_watched", "scrobble_stop")
                and self.on_media_completed is not None
                and self.multi_tracker.eligibility.live_viewing(parsed).eligible
            ):
                self.create_task(self.on_media_completed(parsed))

            # Real-time multi-server watched status and rating mirroring
            if is_sync_trigger and self.settings_mgr.is_multi_server_mirroring_enabled():
                src_server = self._mirror_source_server(endpoint_name)
                self._schedule_delivery(
                    self.record_mirror_delivery(
                        event_id, self.reverse_sync_mgr.mirror_watched_status(parsed, source_server=src_server)
                    ),
                    completion=completion_media,
                )
            elif action_taken == "rate" and self.settings_mgr.is_multi_server_mirroring_enabled() and parsed.rating:
                src_server = self._mirror_source_server(endpoint_name)
                self.create_task(
                    self.record_mirror_delivery(
                        event_id,
                        self.reverse_sync_mgr.mirror_rating(parsed, float(parsed.rating), source_server=src_server),
                    )
                )

            if not released_rejection:
                self._schedule_delivery(
                    self.execute_multi_tracker_dispatch(
                        playback_media,
                        action_taken,
                        event,
                        playback_media.progress,
                        event_id=event_id,
                        prepared_simkl=prepared_simkl,
                    ),
                    completion=completion_media,
                )

            self._record_request(endpoint_name, 200)
            root_status = "success"
            if event == "library.new" and not result.get("queued"):
                root_status = delivery_outcome(result).legacy_state
            return {"status": root_status, "event": event, "action": action_taken, "result": result}

        except Exception as e:
            self.logger.error(f"Error executing Trakt action for {parsed.title}: {e}", exc_info=True)
            if (
                event == "library.new"
                and "sync_collection" not in completed_writes
                and self.settings_mgr.is_sync_collection_enabled()
            ):
                if self._trakt_skip(parsed, "collection") is None:
                    enqueue_for_event("sync_collection", parsed.to_trakt_collection_payload(), error=str(e))
                    self.metrics_registry.record_collection(parsed.media_type, "queued")
            elif event == "media.rate" and "sync_ratings" not in completed_writes:
                if self._trakt_skip(parsed, "ratings") is None:
                    enqueue_for_event("sync_ratings", parsed.to_trakt_rating_payload(), error=str(e))
                    self.metrics_registry.record_rating("queued")
            safe_error = sanitize_credentials(str(e))
            secret = getattr(self.config, "WEBHOOK_SECRET", "")
            if secret and secret in safe_error:
                safe_error = safe_error.replace(secret, "●●●●●●●●")
            failure_result = {"error": safe_error, "queued": False}
            self._prepare_retry_status(failure_result, queued_item_ids)
            fail_trace = list(trace)
            fail_step = make_trace_step(
                "delivery",
                "hold" if failure_result["queued"] else "fail",
                "Queued for retry after error" if failure_result["queued"] else safe_error[:180],
            )
            for idx, step in enumerate(fail_trace):
                if isinstance(step, dict) and step.get("gate") == "delivery":
                    fail_trace[idx] = fail_step
                    break
            else:
                fail_trace.append(fail_step)
            self._publish_trace(fail_trace)
            event_id = self.log_event(parsed, action_taken, failure_result, decision_trace=fail_trace)
            self._attach_retries(queued_item_ids, event_id)
            if prepared_simkl is not None:
                self.queue_mgr.attach_prepared_simkl_completion(prepared_simkl, event_id)
            self._record_request(endpoint_name, 500)
            return {"status": "error", "error": safe_error, "queued": failure_result["queued"]}
