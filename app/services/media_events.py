"""Normalized live-media workflows with explicit per-application dependencies."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Coroutine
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
    build_threshold_step,
    make_trace_step,
    normalize_source_label,
    record_decision_trace,
)
from app.services.eligibility import OBSERVATION_EXCLUDED_REASON, is_viewing_observation
from app.services.log_manager import sanitize_credentials
from app.services.result_normalizer import RetryDisposition, delivery_outcome, normalize_result

if TYPE_CHECKING:
    from app.clients.trakt_client import TraktClient
    from app.config import Config
    from app.metrics import MetricsRegistry
    from app.services.automation_rules import AutomationRulesManager
    from app.services.cowatch_manager import CowatchManager
    from app.services.loop_prevention import LoopPreventionManager
    from app.services.multi_tracker import MultiTrackerManager
    from app.services.notifier import Notifier
    from app.services.playback_manager import PlaybackManager
    from app.services.queue_manager import QueueManager
    from app.services.reverse_sync_manager import ReverseSyncManager
    from app.services.settings_manager import SettingsManager
    from app.services.user_manager import UserClientManager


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

    def _trakt_skip(self, parsed: ParsedMedia, capability: str) -> dict[str, Any] | None:
        decision = self.multi_tracker.eligibility.execution(parsed, "trakt", capability)
        return None if decision.eligible else {"status": "skipped", "reason": decision.reason}

    async def execute_automation_route(
        self,
        parsed: ParsedMedia,
        evaluation: dict[str, Any],
        endpoint_name: str,
    ) -> dict[str, Any]:
        """Dispatch one matched route rule through existing tracker and household services."""
        if not self.multi_tracker.eligibility.admits_observation(parsed, endpoint_name):
            self.metrics_registry.record_request(endpoint_name, 200)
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
            record_decision_trace(bypass_trace)
            return {"status": "skipped", "reason": decision[1], "rule": evaluation.get("matched_rule")}
        trace = build_base_trace(source=source_label)
        trace.append(build_automation_rule_step(evaluation))
        event = parsed.event
        completion = self.completion_policy.decide(parsed.media_type, parsed.progress)
        threshold = completion.required_threshold
        if event == "media.scrobble" and not completion.eligible:
            self.logger.info(
                "Completion deferred: %s; source %s, event %s, progress %.1f%%, required %.1f%%; "
                "playback session retained: true; watched history dispatched: false.",
                sanitize_credentials(parsed.title),
                source_label,
                event,
                parsed.progress,
                threshold,
            )
            record_decision_trace(
                trace
                + [
                    build_threshold_step(
                        event=event,
                        media_type=parsed.media_type,
                        progress=parsed.progress,
                        threshold=threshold,
                        already_scrobbled=False,
                    )
                ]
            )
            self.metrics_registry.record_request(endpoint_name, 200)
            return {
                "status": "deferred",
                "reason": "below_completion_threshold",
                "progress": parsed.progress,
                "threshold": threshold,
            }
        requested_trackers = [str(item).lower() for item in evaluation.get("trackers", [])]
        profiles = [str(item).strip() for item in evaluation.get("profiles", []) if str(item).strip()]
        aliases = {"myanimelist": "mal"}
        requested_trackers = list(dict.fromkeys(aliases.get(item, item) for item in requested_trackers))
        selected = [tracker for tracker in requested_trackers if self.settings_mgr.is_tracker_enabled(tracker)]
        disabled_trackers = [tracker for tracker in requested_trackers if tracker not in selected]
        profiles = list(
            dict.fromkeys(profile for profile in profiles if profile.lower() != (parsed.username or "").lower())
        )
        result: dict[str, Any] = {"status": "success", "automation": evaluation, "trackers": [], "skipped": {}}
        result["skipped"].update(
            {
                tracker: {"status": "skipped", "reason": "Tracker is paused in global settings."}
                for tracker in disabled_trackers
            }
        )
        action_taken = "automation_route"
        queued_item_ids: list[int] = []
        source_service = "standalone" if endpoint_name == "api_scrobble" else None

        def enqueue_route(event_type: str, payload: dict[str, Any], reason: str, response: Any = None) -> None:
            queued_item_ids.append(
                self._enqueue_retry(
                    event_type,
                    payload,
                    reason,
                    route_queue_username,
                    response=response,
                    media=parsed,
                    source_service=source_service,
                    live_completion=parsed.event == "media.scrobble",
                )
            )

        route_queue_username = parsed.username
        active_client = self.user_mgr.get_client(parsed.username)
        if not active_client.is_authenticated():
            active_client = self.trakt
            route_queue_username = "default"
        if active_client is self.trakt:
            route_queue_username = "default"

        if event in {"media.play", "media.resume"}:
            action_taken = "scrobble_start"
            self.playback_mgr.update_playback(parsed, state="playing")
            if selected:
                result = await self.multi_tracker.dispatch_scrobble(
                    "start", parsed, active_client, parsed.progress, selected_trackers=selected
                )
        elif event == "media.pause":
            action_taken = "scrobble_pause"
            self.playback_mgr.update_playback(parsed, state="paused")
            if selected:
                result = await self.multi_tracker.dispatch_scrobble(
                    "pause", parsed, active_client, parsed.progress, selected_trackers=selected
                )
        elif event in {"media.stop", "media.scrobble"}:
            completion = self.completion_policy.decide(parsed.media_type, parsed.progress)
            threshold = completion.required_threshold
            # A server's watched signal is not proof that Omniscrobble's
            # configured completion threshold was reached. Defer it and keep
            # the active playback session available for subsequent progress.
            if event == "media.scrobble" and not completion.eligible:
                self.logger.info(
                    "Completion deferred: %s; source %s, event %s, progress %.1f%%, required %.1f%%; "
                    "playback session retained: true; watched history dispatched: false.",
                    sanitize_credentials(parsed.title),
                    source_label,
                    event,
                    parsed.progress,
                    threshold,
                )
                threshold_step = build_threshold_step(
                    event=event,
                    media_type=parsed.media_type,
                    progress=parsed.progress,
                    threshold=threshold,
                    already_scrobbled=False,
                )
                if threshold_step:
                    trace.append(threshold_step)
                record_decision_trace(trace)
                self.metrics_registry.record_request(endpoint_name, 200)
                return {
                    "status": "deferred",
                    "reason": "below_completion_threshold",
                    "progress": parsed.progress,
                    "threshold": threshold,
                }
            finished = self.playback_mgr.stop_playback(parsed)
            if finished and finished.get("scrobbled"):
                threshold_step = build_threshold_step(
                    event=event,
                    media_type=parsed.media_type,
                    progress=parsed.progress,
                    threshold=self.settings_mgr.get_effective_threshold(parsed.media_type),
                    already_scrobbled=True,
                )
                if threshold_step:
                    trace.append(threshold_step)
                record_decision_trace(trace)
                self.metrics_registry.record_request(endpoint_name, 200)
                return {
                    "status": "ignored",
                    "reason": "Watch already recorded for this playback session",
                    "rule": evaluation.get("matched_rule"),
                }
            if finished:
                parsed = parsed.model_copy(
                    update={
                        "progress": max(parsed.progress, float(finished.get("progress") or 0.0)),
                        "duration_ms": parsed.duration_ms or finished.get("duration_ms"),
                        "view_offset_ms": parsed.view_offset_ms
                        if parsed.view_offset_ms is not None
                        else finished.get("view_offset_ms"),
                    }
                )
            action = "scrobble" if event == "media.scrobble" else "stop"
            action_taken = (
                "mark_watched"
                if event == "media.scrobble"
                else (
                    "scrobble_stop"
                    if parsed.progress >= self.settings_mgr.get_effective_threshold(parsed.media_type)
                    else "playback_stopped"
                )
            )
            if selected:
                result = await self.multi_tracker.dispatch_scrobble(
                    action, parsed, active_client, parsed.progress, selected_trackers=selected
                )
            threshold = self.settings_mgr.get_effective_threshold(parsed.media_type)
            if "trakt" in selected:
                trakt_result = result.get("trakt")
                if self.is_temporary_error(trakt_result):
                    payload = parsed.to_trakt_scrobble_payload()
                    payload["progress"] = 100.0 if event == "media.scrobble" else parsed.progress
                    enqueue_route(
                        "scrobble_stop", payload, str(cast(dict[str, Any], trakt_result).get("error", "")), trakt_result
                    )
                    result["queued"] = True
                if event == "media.scrobble":
                    watched_at = self.now(timezone.utc).isoformat()
                    history_payload = parsed.to_trakt_history_payload(watched_at=watched_at)
                    history_result = self._trakt_skip(parsed, "history")
                    if history_result is None:
                        history_result = await self.multi_tracker.eligibility.send(
                            parsed, "trakt", "history", active_client.sync_history(history_payload)
                        )
                    if self.is_temporary_error(history_result):
                        enqueue_route(
                            "sync_history", history_payload, str(history_result.get("error", "")), history_result
                        )
                        result["queued"] = True
                    result["trakt_history"] = history_result
            if (
                event == "media.scrobble" or (action == "stop" and parsed.progress >= threshold)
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
        elif event == "library.new":
            action_taken = "collection"
            if "trakt" in selected and self.config.SYNC_COLLECTION:
                collection_payload = parsed.to_trakt_collection_payload()
                collection_result = self._trakt_skip(parsed, "collection")
                if collection_result is None:
                    collection_result = await self.multi_tracker.eligibility.send(
                        parsed, "trakt", "collection", active_client.sync_collection(collection_payload)
                    )
                result = {
                    "status": "success",
                    "trackers": ["trakt"],
                    "trakt": collection_result,
                    "automation": evaluation,
                }
                if self.is_temporary_error(collection_result):
                    enqueue_route("sync_collection", collection_payload, str(collection_result.get("error", "")))
                    result["queued"] = True
                elif collection_result.get("status") != "skipped":
                    self.metrics_registry.record_collection(parsed.media_type, "success")
                if collection_result.get("status") != "skipped":
                    self.scrobble_stats["collections"] = self.scrobble_stats.get("collections", 0) + 1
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
            }
            action_taken = "pending_review"

        if disabled_trackers:
            result.setdefault("skipped", {}).update(
                {
                    tracker: {"status": "skipped", "reason": "Tracker is paused in global settings."}
                    for tracker in disabled_trackers
                }
            )
        if not result.get("automation"):
            result["automation"] = evaluation
        threshold = self.completion_policy.decide(parsed.media_type, parsed.progress).required_threshold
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
        threshold_step = build_threshold_step(
            event=event,
            media_type=parsed.media_type,
            progress=parsed.progress,
            threshold=threshold,
            scrobble_mode="scrobble",
            sync_collection=self.config.SYNC_COLLECTION,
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
        record_decision_trace(trace)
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
        self._attach_retries(queued_item_ids, event_id)
        if profile_sync:
            profile_trackers = selected
            if not requested_trackers:
                profile_trackers = [
                    tracker
                    for tracker in ("trakt", "simkl", "anilist", "mal")
                    if self.settings_mgr.is_tracker_enabled(tracker)
                ]
            self.create_task(
                self.execute_cowatch_sync_for_event(
                    parsed,
                    action_taken,
                    profiles,
                    event_id,
                    selected_trackers=profile_trackers,
                    source_service=source_service,
                )
            )
        is_sync_trigger = event == "media.scrobble" or (event == "media.stop" and parsed.progress >= threshold)
        if action_taken in {"mark_watched", "scrobble_stop", "rate"}:
            self.create_task(self.notifier.dispatch(parsed, action_taken))
        if is_sync_trigger and self.settings_mgr.is_multi_server_mirroring_enabled():
            source_server = "plex" if endpoint_name == "webhook" else endpoint_name
            self.create_task(
                self.record_mirror_delivery(
                    event_id,
                    self.reverse_sync_mgr.mirror_watched_status(parsed, source_server=source_server),
                )
            )
        self.metrics_registry.record_request(endpoint_name, 200)
        return {
            "status": result.get("status", "success"),
            "event_id": event_id,
            "action": action_taken,
            "result": result,
            "rule": evaluation.get("matched_rule"),
        }

    async def process_media_event(
        self,
        parsed: ParsedMedia,
        endpoint_name: str = "webhook",
        skip_automation_rules: bool = False,
    ) -> dict[str, Any]:
        if parsed.view_offset_ms is None and parsed.event in {"media.stop", "media.scrobble"}:
            recovered_progress = self.playback_mgr.recover_progress(parsed)
            if recovered_progress is not None:
                parsed = parsed.model_copy(update={"progress": max(parsed.progress, recovered_progress)})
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
                        parsed.event == "media.stop"
                        and parsed.progress
                        >= self.completion_policy.decide(parsed.media_type, parsed.progress).required_threshold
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
                record_decision_trace(
                    [
                        make_trace_step("auth", "pass"),
                        make_trace_step("server_enabled", "pass", source_label),
                        make_trace_step("loop_prevention", "skip", "Suppressed echo from recent sync"),
                    ]
                )
                self.metrics_registry.record_request(endpoint_name, 200)
                return {"status": "ignored", "reason": "loop_prevention", "key": identifier}

        # Existing filters remain the first gate before the ordered automation policy.
        eligibility = self.multi_tracker.eligibility
        if is_viewing_observation(parsed.event) and eligibility.observation_guard_enabled:
            if not eligibility.admits_observation(parsed, endpoint_name):
                self.metrics_registry.record_request(endpoint_name, 200)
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
                bypass_trace.append(make_trace_step("delivery", "skip", "trakt: skipped"))
                record_decision_trace(bypass_trace)
                self.metrics_registry.record_request(endpoint_name, 200)
                self.log_event(parsed, "bypassed", {"reason": bypass_reason}, decision_trace=bypass_trace)
                return {"status": "ignored", "reason": bypass_reason}

        trace = build_base_trace(source=source_label)
        rule_event = {
            "server": parsed.server_type or endpoint_name,
            "library": parsed.library_section_title,
            "media_type": parsed.media_type,
            "device": parsed.device,
            "player": parsed.player,
            "user": parsed.username,
        }
        rule_evaluation = (
            {"decision": "allow", "reason": "Approved by an administrator.", "matched_rule": None, "conflicts": []}
            if skip_automation_rules
            else self.automation_rules_mgr.evaluate(rule_event)
        )
        decision = rule_evaluation.get("decision", "allow")
        if decision == "route":
            return await self.execute_automation_route(parsed, rule_evaluation, endpoint_name)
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
            record_decision_trace(trace)
            review_payload = parsed.model_dump(exclude=REVIEW_MEDIA_EXCLUDED_FIELDS) if decision == "review" else None
            event_id = self.log_event(
                parsed,
                action,
                {"status": status, "reason": reason},
                rule_evaluation=rule_evaluation,
                review_payload=review_payload,
                review_evidence=ReviewEvidence.capture(parsed, endpoint_name) if review_payload else None,
                decision_trace=trace,
            )
            self.metrics_registry.record_request(endpoint_name, 200)
            return {
                "status": status,
                "event_id": event_id,
                "reason": reason,
                "rule": rule_evaluation.get("matched_rule"),
            }

        active_client = self.user_mgr.get_client(parsed.username)
        if not active_client.is_authenticated():
            active_client = self.trakt
            queue_username = "default"
        if active_client is self.trakt:
            queue_username = "default"

        if self.settings_mgr.is_tracker_enabled("trakt") and not active_client.is_authenticated():
            self.logger.warning(
                (
                    "Trakt is not authenticated for user '"
                    f"{parsed.username}"
                    "' or default! Run 'python auth.py' or visit /aut"
                    "h to authorize."
                )
            )
            trace.append(make_trace_step("delivery", "fail", "Trakt not authenticated"))
            record_decision_trace(trace)
            self.metrics_registry.record_request(endpoint_name, 200)
            return {"status": "error", "message": "Trakt not authenticated"}

        event = parsed.event
        scrobble_payload = parsed.to_trakt_scrobble_payload()
        result: dict[str, Any] = {}
        action_taken = "none"
        threshold = self.completion_policy.decide(parsed.media_type, parsed.progress).required_threshold

        history_payload = (
            parsed.to_trakt_history_payload(watched_at=self.now(timezone.utc).isoformat())
            if event == "media.scrobble"
            else {}
        )
        attempted_writes: set[str] = set()
        completed_writes: set[str] = set()

        async def send_trakt_write(event_type: str, capability: str, payload: dict[str, Any]) -> dict[str, Any]:
            skipped = self._trakt_skip(parsed, capability)
            if skipped is not None:
                completed_writes.add(event_type)
                return skipped
            attempted_writes.add(event_type)
            response: dict[str, Any] = await self.multi_tracker.eligibility.send(
                parsed, "trakt", capability, getattr(active_client, event_type)(payload)
            )
            completed_writes.add(event_type)
            return response

        async def send_history_write(event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
            response = await send_trakt_write(event_type, "history", payload)
            temporary = self.is_temporary_error(response)
            if temporary:
                enqueue_for_event(event_type, payload, error=str(response.get("error", "")), response=response)
            if event_type == "scrobble_stop":
                state = "skipped" if response.get("status") == "skipped" else "success"
                if temporary:
                    outcome = delivery_outcome(response, duplicate_sensitive=True)
                    state = "queued" if outcome.queue_status == "pending" else "failed"
                self.metrics_registry.record_scrobble(parsed.media_type, state)
            return response

        try:
            session_cowatch_override: str | None = None
            if event == "library.new":
                if not self.config.SYNC_COLLECTION:
                    threshold_step = build_threshold_step(
                        event=event,
                        media_type=parsed.media_type,
                        progress=parsed.progress,
                        threshold=threshold,
                        sync_collection=False,
                    )
                    if threshold_step:
                        trace.append(threshold_step)
                    record_decision_trace(trace)
                    self.metrics_registry.record_request(endpoint_name, 200)
                    return {"status": "ignored", "reason": "Collection sync is disabled (SYNC_COLLECTION=false)"}

                action_taken = "collection"
                self.logger.info(f"Adding new media to Trakt collection: {parsed.title}")
                col_payload = parsed.to_trakt_collection_payload()
                result = await send_trakt_write("sync_collection", "collection", col_payload)
                if self.is_temporary_error(result):
                    enqueue_for_event("sync_collection", col_payload, error=str(result.get("error", "")))
                    result["queued"] = True
                    self.metrics_registry.record_collection(parsed.media_type, "queued")
                elif result.get("status") != "skipped":
                    self.metrics_registry.record_collection(parsed.media_type, "success")

                collection_skipped = result.get("status") == "skipped"
                if not collection_skipped:
                    self.scrobble_stats["collections"] = self.scrobble_stats.get("collections", 0) + 1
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
                record_decision_trace(trace)
                event_id = self.log_event(
                    parsed, action_taken, result, rule_evaluation=rule_evaluation, decision_trace=trace
                )
                self._attach_retries(queued_item_ids, event_id)
                if self.config.NOTIFY_ON_COLLECTION and not collection_skipped:
                    self.create_task(self.notifier.dispatch(parsed, "collection"))
                self.metrics_registry.record_request(endpoint_name, 200)
                return {"status": "success", "event": "library.new", "action": "collection", "result": result}

            elif event == "media.scrobble":
                if not self.completion_policy.decide(parsed.media_type, parsed.progress).eligible:
                    self.logger.info(
                        "Completion deferred: %s; source %s, event %s, progress %.1f%%, required %.1f%%; "
                        "playback session retained: true; watched history dispatched: false.",
                        sanitize_credentials(parsed.title),
                        source_label,
                        event,
                        parsed.progress,
                        threshold,
                    )
                    threshold_step = build_threshold_step(
                        event=event,
                        media_type=parsed.media_type,
                        progress=parsed.progress,
                        threshold=threshold,
                        already_scrobbled=False,
                    )
                    if threshold_step:
                        trace.append(threshold_step)
                    record_decision_trace(trace)
                    self.metrics_registry.record_request(endpoint_name, 200)
                    return {
                        "status": "deferred",
                        "reason": "below_completion_threshold",
                        "progress": parsed.progress,
                        "threshold": threshold,
                    }
                session_cowatch_override = self.playback_mgr.get_cowatch_override(parsed)
                finished = self.playback_mgr.stop_playback(parsed)
                if finished and finished.get("cowatch_override") and not session_cowatch_override:
                    session_cowatch_override = finished.get("cowatch_override")
                if finished and finished.get("scrobbled"):
                    dup_step = build_threshold_step(
                        event=event,
                        media_type=parsed.media_type,
                        progress=parsed.progress,
                        threshold=threshold,
                        already_scrobbled=True,
                    )
                    if dup_step:
                        trace.append(dup_step)
                    record_decision_trace(trace)
                    self.metrics_registry.record_request(endpoint_name, 200)
                    return {"status": "ignored", "reason": "Watch already recorded for this playback session"}
                action_taken = "mark_watched"
                self.logger.info(f"Marking as watched in Trakt: {parsed.title} for user {parsed.username}")

                scrobble_payload["progress"] = 100.0
                scrobble_res = await send_history_write("scrobble_stop", scrobble_payload)
                history_res = await send_history_write("sync_history", history_payload)
                result = {"scrobble": scrobble_res, "history": history_res}

                if self.multi_tracker.eligibility.live_viewing(parsed).eligible:
                    self.record_watch_stat(parsed)

            elif event == "media.rate":
                action_taken = "rate"
                rating_val = parsed.rating or 10
                self.logger.info(
                    f"Syncing rating to Trakt: {parsed.title} -> {rating_val}/10 for user {parsed.username}"
                )
                rating_payload = parsed.to_trakt_rating_payload()
                result = await send_trakt_write("sync_ratings", "ratings", rating_payload)
                if self.is_temporary_error(result):
                    enqueue_for_event("sync_ratings", rating_payload, error=str(result.get("error", "")))
                    result["queued"] = True
                    self.metrics_registry.record_rating("queued")
                elif result.get("status") != "skipped":
                    self.metrics_registry.record_rating("success")
                self.scrobble_stats["ratings"] += 1

            elif self.config.SCROBBLE_MODE == "scrobble":
                if event in ("media.play", "media.resume"):
                    action_taken = "scrobble_start"
                    self.logger.info(f"Scrobble start: {parsed.title} ({parsed.progress:.1f}%)")
                    self.playback_mgr.update_playback(parsed, state="playing")
                    result = await send_trakt_write("scrobble_start", "realtime_playback", scrobble_payload)
                elif event == "media.pause":
                    self.playback_mgr.update_playback(parsed, state="paused")
                    if parsed.progress >= threshold:
                        if self.playback_mgr.is_scrobbled(parsed):
                            dup_step = build_threshold_step(
                                event=event,
                                media_type=parsed.media_type,
                                progress=parsed.progress,
                                threshold=threshold,
                                already_scrobbled=True,
                            )
                            if dup_step:
                                trace.append(dup_step)
                            record_decision_trace(trace)
                            self.metrics_registry.record_request(endpoint_name, 200)
                            return {"status": "ignored", "reason": "Watch already recorded for this playback session"}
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
                        result = await send_history_write("scrobble_stop", scrobble_payload)
                        if self.multi_tracker.eligibility.live_viewing(parsed).eligible:
                            self.record_watch_stat(parsed)
                            self.playback_mgr.mark_scrobbled(parsed)
                    else:
                        action_taken = "scrobble_pause"
                        self.logger.info(f"Scrobble pause: {parsed.title} ({parsed.progress:.1f}%)")
                        result = await send_trakt_write("scrobble_pause", "realtime_playback", scrobble_payload)
                elif event == "media.stop":
                    session_cowatch_override = self.playback_mgr.get_cowatch_override(parsed)
                    finished = self.playback_mgr.stop_playback(parsed)
                    if finished and finished.get("cowatch_override") and not session_cowatch_override:
                        session_cowatch_override = finished.get("cowatch_override")
                    if finished and finished.get("scrobbled"):
                        dup_step = build_threshold_step(
                            event=event,
                            media_type=parsed.media_type,
                            progress=parsed.progress,
                            threshold=threshold,
                            already_scrobbled=True,
                        )
                        if dup_step:
                            trace.append(dup_step)
                        record_decision_trace(trace)
                        self.metrics_registry.record_request(endpoint_name, 200)
                        return {"status": "ignored", "reason": "Watch already recorded for this playback session"}
                    if finished:
                        # Some servers send a stop event with a zero or missing
                        # offset. Use the best position captured during playback.
                        parsed = parsed.model_copy(
                            update={
                                "progress": max(parsed.progress, float(finished.get("progress") or 0.0)),
                                "duration_ms": parsed.duration_ms or finished.get("duration_ms"),
                                "view_offset_ms": parsed.view_offset_ms
                                if parsed.view_offset_ms is not None
                                else finished.get("view_offset_ms"),
                            }
                        )
                        scrobble_payload = parsed.to_trakt_scrobble_payload()
                    if parsed.progress >= threshold:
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
                        result = await send_history_write("scrobble_stop", scrobble_payload)
                        if self.multi_tracker.eligibility.live_viewing(parsed).eligible:
                            self.record_watch_stat(parsed)
                    else:
                        action_taken = "playback_stopped"
                        self.logger.info(
                            f"Playback stopped below threshold {threshold}%: {parsed.title} ({parsed.progress:.1f}%)"
                        )
                        # Eligible trackers can close the playback session below the watched threshold.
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
                    scrobble_mode=self.config.SCROBBLE_MODE,
                )
                if skip_step:
                    trace.append(skip_step)
                record_decision_trace(trace)
                self.metrics_registry.record_request(endpoint_name, 200)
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
            is_sync_trigger = event == "media.scrobble" or (
                action_taken == "scrobble_stop" and parsed.progress >= threshold
            )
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

            self._prepare_retry_status(result, queued_item_ids)
            threshold_step = build_threshold_step(
                event=event,
                media_type=parsed.media_type,
                progress=parsed.progress,
                threshold=threshold,
                scrobble_mode=self.config.SCROBBLE_MODE,
                sync_collection=self.config.SYNC_COLLECTION,
            )
            if threshold_step:
                trace.append(threshold_step)
            initial_delivery = self._tracker_delivery_from_result(result, action_taken)
            if result.get("queued") and "trakt" in initial_delivery:
                initial_delivery["trakt"] = "queued"
            trace.append(build_delivery_step(initial_delivery))
            record_decision_trace(trace)
            event_id = self.log_event(
                parsed,
                action_taken,
                result,
                cowatch_status=cowatch_info,
                rule_evaluation=rule_evaluation,
                decision_trace=trace,
            )
            self._attach_retries(queued_item_ids, event_id)

            if cowatch_targets_to_sync:
                self.create_task(
                    self.execute_cowatch_sync_for_event(
                        parsed,
                        action_taken,
                        cowatch_targets_to_sync,
                        event_id,
                        revalidate_targets=True,
                        source_service=source_service,
                        session_override=session_cowatch_override,
                    )
                )

            if action_taken in ("mark_watched", "scrobble_stop", "rate"):
                partner_target = (
                    (", ".join(cowatch_targets_to_sync) if cowatch_targets_to_sync else None)
                    if (cowatch_info and cowatch_info.get("scheduled"))
                    else None
                )
                self.create_task(self.notifier.dispatch(parsed, action_taken, cowatch_partner=partner_target))

            # Real-time multi-server watched status and rating mirroring
            if is_sync_trigger and self.settings_mgr.is_multi_server_mirroring_enabled():
                src_server = "plex" if endpoint_name in ("webhook", "plex") else endpoint_name
                self.create_task(
                    self.record_mirror_delivery(
                        event_id, self.reverse_sync_mgr.mirror_watched_status(parsed, source_server=src_server)
                    )
                )
            elif action_taken == "rate" and self.settings_mgr.is_multi_server_mirroring_enabled() and parsed.rating:
                src_server = "plex" if endpoint_name in ("webhook", "plex") else endpoint_name
                self.create_task(
                    self.record_mirror_delivery(
                        event_id,
                        self.reverse_sync_mgr.mirror_rating(parsed, float(parsed.rating), source_server=src_server),
                    )
                )

            self.create_task(
                self.execute_multi_tracker_dispatch(parsed, action_taken, event, parsed.progress, event_id=event_id)
            )

            self.metrics_registry.record_request(endpoint_name, 200)
            return {"status": "success", "event": event, "action": action_taken, "result": result}

        except Exception as e:
            self.logger.error(f"Error executing Trakt action for {parsed.title}: {e}", exc_info=True)
            if event == "library.new" and "sync_collection" not in completed_writes:
                if self._trakt_skip(parsed, "collection") is None:
                    enqueue_for_event("sync_collection", parsed.to_trakt_collection_payload(), error=str(e))
                    self.metrics_registry.record_collection(parsed.media_type, "queued")
            elif event == "media.scrobble":
                for event_type, payload in (("scrobble_stop", scrobble_payload), ("sync_history", history_payload)):
                    if event_type not in completed_writes and (
                        event_type in attempted_writes or self._trakt_skip(parsed, "history") is None
                    ):
                        attempted = event_type in attempted_writes
                        enqueue_for_event(event_type, payload, error=str(e), interrupted=attempted, attempted=attempted)
                self.metrics_registry.record_scrobble(parsed.media_type, "queued")
            elif event == "media.rate" and "sync_ratings" not in completed_writes:
                if self._trakt_skip(parsed, "ratings") is None:
                    enqueue_for_event("sync_ratings", parsed.to_trakt_rating_payload(), error=str(e))
                    self.metrics_registry.record_rating("queued")
            elif action_taken == "scrobble_stop" and "scrobble_stop" in attempted_writes - completed_writes:
                enqueue_for_event("scrobble_stop", scrobble_payload, error=str(e), interrupted=True)
                self.metrics_registry.record_scrobble(parsed.media_type, "queued")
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
            record_decision_trace(fail_trace)
            event_id = self.log_event(parsed, action_taken, failure_result, decision_trace=fail_trace)
            self._attach_retries(queued_item_ids, event_id)
            self.metrics_registry.record_request(endpoint_name, 500)
            return {"status": "error", "error": safe_error, "queued": failure_result["queued"]}
