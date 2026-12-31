"""Activity delivery classification and event outcome persistence."""

from __future__ import annotations

import asyncio
import datetime
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any, Optional

from app.clocks import Clock, resolve_clock

if TYPE_CHECKING:
    from app.metrics import MetricsRegistry
from app.services.decision_trace import update_trace_delivery
from app.services.log_manager import sanitize_diagnostic_data
from app.services.operation_conversion import LegacyActivityOperation, from_activity_record
from app.services.queue_manager import ELIGIBILITY_MEDIA_KEY
from app.services.result_normalizer import (
    DeliveryOutcome,
    aggregate_delivery_states,
    delivery_outcome,
    normalize_result,
    recorded_outcome,
)


def sanitize_activity_delivery_fields(entry: dict[str, Any], sanitize_text: Callable[[str], str]) -> None:
    """Mask credentials in diagnostics while leaving media and routing facts intact."""
    for field in ("raw_result", "result_status", "cowatch_status", "tracker_delivery_details", "decision_trace"):
        if field in entry:
            entry[field] = sanitize_diagnostic_data(entry[field], sanitize_text)


class ActivityDeliveryManager:
    """Track destination outcomes against activity events using injected state."""

    def __init__(
        self,
        *,
        events: Iterable[dict[str, Any]],
        save_events: Callable[[], None],
        queue: Any,
        log_manager: Any,
        notifier: Any,
        task_factory: Callable[..., Any] | None = None,
        clock: Clock | None = None,
        on_event_updated: Callable[[dict[str, Any]], None] | None = None,
        metrics_registry: MetricsRegistry | None = None,
    ):
        self._clock = resolve_clock(clock)
        self.task_factory = task_factory or asyncio.create_task
        self.events = events
        self.save_events = save_events
        self.queue = queue
        self.log_manager = log_manager
        self.notifier = notifier
        self._on_event_updated = on_event_updated
        self.metrics_registry = metrics_registry

    def _notify_event_updated(self, entry: dict[str, Any]) -> None:
        if self._on_event_updated is not None:
            self._on_event_updated(entry)

    def get_operation(self, event_id: str, *, namespace: str | None = None) -> LegacyActivityOperation | None:
        """Read typed event facts without rewriting legacy history or delivery outcomes."""
        entry = next((event for event in self.events if event.get("event_id") == event_id), None)
        return from_activity_record(entry, namespace=namespace) if entry is not None else None

    def get_delivery_outcomes(self, event_id: str) -> dict[str, DeliveryOutcome]:
        """Read typed destination details without changing or saving legacy events."""
        entry = next((event for event in self.events if event.get("event_id") == event_id), None)
        if entry is None:
            return {}
        outcomes: dict[str, DeliveryOutcome] = {}
        details = entry.get("tracker_delivery_details", {})
        if not isinstance(details, dict):
            details = {}
        for destination, detail in details.items():
            if not isinstance(detail, dict):
                continue
            state = str(detail.get("state", ""))
            category = str(detail.get("category", "unknown"))
            outcome = recorded_outcome(state, category, uncertain="uncertain" in str(detail.get("reason", "")).lower())
            if outcome is not None:
                outcomes[destination] = outcome
        # Old activity entries can predate detailed delivery history.
        badges = entry.get("tracker_delivery", {})
        if not isinstance(badges, dict):
            badges = {}
        for destination, state in badges.items():
            if destination not in outcomes:
                outcome = recorded_outcome(str(state), "unknown")
                if outcome is not None:
                    outcomes[destination] = outcome
        return outcomes

    def _tracker_result_state(self, result: Any) -> str:
        """Reduce upstream responses to a small, safe status for activity badges."""
        return delivery_outcome(result).legacy_state

    def _tracker_delivery_from_result(self, result: dict[str, Any], action: str) -> dict[str, str]:
        """Extract known delivery results from synchronous Trakt and manual dispatches."""
        delivery: dict[str, str] = {}
        synced = result.get("synced_trackers")
        if not isinstance(synced, list):
            synced = result.get("removed_trackers")
        raw_errors = result.get("errors")
        errors: dict[str, Any] = raw_errors if isinstance(raw_errors, dict) else {}
        if isinstance(synced, list) or errors:
            synced_list = synced if isinstance(synced, list) else []
            aliases = {"myanimelist": "mal"}
            delivery.update(
                {aliases.get(str(tracker).lower(), str(tracker).lower()): "success" for tracker in synced_list}
            )
            delivery.update({aliases.get(str(tracker).lower(), str(tracker).lower()): "failed" for tracker in errors})
            skipped = result.get("skipped")
            if isinstance(skipped, dict):
                delivery.update(
                    {aliases.get(str(tracker).lower(), str(tracker).lower()): "skipped" for tracker in skipped}
                )
            queued = result.get("queued_trackers")
            if isinstance(queued, list):
                delivery.update(
                    {aliases.get(str(tracker).lower(), str(tracker).lower()): "queued" for tracker in queued}
                )
            return delivery
        aliases = {"myanimelist": "mal"}
        reported_trackers = result.get("trackers", [])
        if not isinstance(reported_trackers, list):
            reported_trackers = []
        for tracker in reported_trackers:
            tracker_key = aliases.get(str(tracker).lower(), str(tracker).lower())
            result_key = "myanimelist" if tracker_key == "mal" else tracker_key
            delivery[tracker_key] = self._tracker_result_state(result.get(result_key))
        raw_skipped = result.get("skipped")
        skipped_map: dict[str, Any] = raw_skipped if isinstance(raw_skipped, dict) else {}
        for tracker in skipped_map:
            delivery[aliases.get(str(tracker).lower(), str(tracker).lower())] = "skipped"
        if delivery or isinstance(result.get("trackers"), list):
            return delivery
        if action in {"bypassed", "none"} or result.get("status") in {"ignored", "skipped"}:
            delivery["trakt"] = "skipped"
        else:
            delivery["trakt"] = self._tracker_result_state(result)
        return delivery

    def update_event_tracker_delivery(
        self,
        event_id: str,
        delivery: dict[str, str],
        results: Optional[dict[str, Any]] = None,
    ) -> bool:
        """Persist asynchronous tracker outcomes onto the originating activity event."""
        for event_entry in self.events:
            if event_entry.get("event_id") != event_id:
                continue
            now = datetime.datetime.fromtimestamp(self._clock(), datetime.timezone.utc).isoformat()
            current = event_entry.setdefault("tracker_delivery", {})
            details = event_entry.setdefault("tracker_delivery_details", {})
            for tracker, state in delivery.items():
                if state not in {"success", "queued", "failed", "skipped", "partial"}:
                    continue
                current[tracker] = state
                detail = details.setdefault(tracker, {"attempts": 0, "history": []})
                result = (results or {}).get(tracker)
                reason = self._delivery_reason(state, result)
                category = self._delivery_category(state, result)
                effective_result = (
                    result
                    if result is not None
                    else ({"status": "error", "error": reason} if state == "failed" else {"reason": reason})
                )
                normalized = normalize_result(effective_result)
                retry_outcome = delivery_outcome(
                    effective_result,
                    duplicate_sensitive=event_entry.get("action")
                    in {"mark_watched", "scrobble_stop", "manual_scrobble"},
                )
                detail.update({"state": state, "reason": reason, "updated_at": now})
                detail["category"] = category
                detail["http_status"] = normalized.status_code
                detail["retryable"] = normalized.retryable
                detail["retry_disposition"] = retry_outcome.retry.value
                detail["attempts"] = int(detail.get("attempts", 0)) + 1
                if self.metrics_registry is not None:
                    self.metrics_registry.record_tracker_dispatch(
                        tracker,
                        str(event_entry.get("type") or "unknown").lower(),
                        state,
                    )
                history = detail.setdefault("history", [])
                history.append(
                    {
                        "state": state,
                        "category": category,
                        "reason": reason,
                        "http_status": normalized.status_code,
                        "retryable": normalized.retryable,
                        "retry_disposition": retry_outcome.retry.value,
                        "timestamp": now,
                    }
                )
                del history[:-10]
            event_entry["delivery_status"] = self._aggregate_delivery_status(current)
            if event_entry["delivery_status"] == "success" and event_entry.get("result_status") in {
                "error",
                "failed",
                "ignored",
                "skipped",
            }:
                event_entry["result_status"] = "ok"
            elif event_entry["delivery_status"] == "queued" and event_entry.get("result_status") in {
                "error",
                "failed",
                "ignored",
                "skipped",
            }:
                event_entry["result_status"] = "queued"
            if isinstance(event_entry.get("decision_trace"), list) and event_entry["decision_trace"]:
                update_trace_delivery(event_entry["decision_trace"], current)
                sanitize_activity_delivery_fields(event_entry, self.log_manager.sanitize_line)
            self.save_events()
            self._notify_event_updated(event_entry)
            return True
        return False

    def _aggregate_delivery_status(self, delivery: dict[str, str]) -> str:
        return aggregate_delivery_states(delivery.values())

    def _delivery_reason(self, state: str, result: Any = None) -> str:
        """Create a concise, redacted explanation for a destination outcome."""
        if isinstance(result, dict):
            for key in ("reason", "error", "message", "errors"):
                value = result.get(key)
                if isinstance(value, str) and value.strip():
                    return str(self.log_manager.sanitize_line(value.strip()))[:240]
                if isinstance(value, list) and value:
                    return str(self.log_manager.sanitize_line(str(value[0])))[:240]
            for value in result.values():
                if isinstance(value, dict):
                    reason = self._delivery_reason(state, value)
                    if reason != self._delivery_reason(state):
                        return reason
                elif isinstance(value, list):
                    for item in value:
                        if isinstance(item, dict):
                            reason = self._delivery_reason(state, item)
                            if reason != self._delivery_reason(state):
                                return reason
        return {
            "success": "Delivered successfully.",
            "queued": "Saved for retry after a temporary error.",
            "failed": "The destination could not process this operation.",
            "partial": "Some household destinations did not complete the operation.",
            "skipped": "The destination did not receive this event.",
        }.get(state, "Outcome recorded.")

    def _delivery_category(self, state: str, result: Any = None) -> str:
        """Classify an outcome without exposing raw upstream responses."""
        if state in {"success", "queued", "partial"}:
            return {"success": "delivered", "queued": "queued", "partial": "partial"}[state]
        if state == "skipped":
            reason = self._delivery_reason(state, result).lower()
            return (
                "unsupported"
                if any(
                    term in reason
                    for term in ("unsupported", "does not support", "not applicable", "not configured", "disabled")
                )
                else "intentional_skip"
            )
        if state == "failed":
            if "uncertain" in self._delivery_reason(state, result).lower():
                return "transient"
            if result is None:
                return "unknown_failure"
            category = normalize_result(result).category
            if category in {"intentional_skip", "delivered", "unsupported"}:
                return "unknown_failure"
            return category

        return normalize_result(result).category

    def _initial_delivery_details(
        self, result: dict[str, Any], delivery: dict[str, str], *, action: str | None = None
    ) -> dict[str, dict[str, Any]]:
        """Build compact, redacted destination details for a newly recorded event."""
        now = datetime.datetime.fromtimestamp(self._clock(), datetime.timezone.utc).isoformat()
        details: dict[str, dict[str, Any]] = {}
        for tracker, state in delivery.items():
            tracker_result = result.get(tracker)
            if tracker == "mal":
                tracker_result = result.get("myanimelist", tracker_result)
            skipped_result = result.get("skipped", {})
            if tracker_result is None and isinstance(skipped_result, dict):
                tracker_result = skipped_result.get(tracker)
            errors = result.get("errors")
            if isinstance(errors, dict) and tracker in errors:
                tracker_result = {"error": errors[tracker]}
            reason = self._delivery_reason(state, tracker_result)
            category = self._delivery_category(state, tracker_result)
            normalized = normalize_result(tracker_result)
            retry_outcome = delivery_outcome(
                tracker_result,
                duplicate_sensitive=action in {"mark_watched", "scrobble_stop", "manual_scrobble"},
            )
            details[tracker] = {
                "state": state,
                "category": category,
                "reason": reason,
                "http_status": normalized.status_code,
                "retryable": normalized.retryable,
                "retry_disposition": retry_outcome.retry.value,
                "attempts": 1,
                "updated_at": now,
                "history": [
                    {
                        "state": state,
                        "category": category,
                        "reason": reason,
                        "http_status": normalized.status_code,
                        "retryable": normalized.retryable,
                        "retry_disposition": retry_outcome.retry.value,
                        "timestamp": now,
                    }
                ],
            }
        return details

    def record_queue_delivery(
        self,
        event_id: str,
        event_type: str,
        queue_item_id: int,
        state: str,
        reason: str,
        attempt: int,
    ) -> None:
        """Attach a queue retry result and aggregate queue state to its source event."""
        tracker = "simkl" if event_type.startswith("simkl_") else "trakt"
        destination = (
            f"{tracker.title()} · {event_type.removeprefix('simkl_').replace('_', ' ')} · queue {queue_item_id}"
        )
        safe_reason = self.log_manager.sanitize_line(reason.strip())[:240] if reason else self._delivery_reason(state)
        category = self._delivery_category(state, {"error": safe_reason} if reason else None)
        normalized = normalize_result({"error": safe_reason} if reason else None)
        retry_outcome = delivery_outcome(
            {"status": "error", "error": safe_reason} if reason else None,
            duplicate_sensitive=event_type == "sync_history",
        )
        now = datetime.datetime.fromtimestamp(self._clock(), datetime.timezone.utc).isoformat()
        item = self.queue.get_item(queue_item_id, include_eligibility=True)
        eligibility = item.get(ELIGIBILITY_MEDIA_KEY) if item and item["event_id"] == event_id else None
        household_destination = (
            f"{item['username']}:{tracker}"
            if item and isinstance(eligibility, dict) and eligibility.get("household") is True
            else None
        )
        for event_entry in self.events:
            if event_entry.get("event_id") != event_id:
                continue
            household_destinations = event_entry.get("cowatch_queue_destinations", {})
            household_destination = household_destination or household_destinations.get(str(queue_item_id))
            if household_destination:
                event_entry.setdefault("cowatch_queue_destinations", {})[str(queue_item_id)] = household_destination
                destination = f"Household · {destination}"
            detail = event_entry.setdefault("tracker_delivery_details", {}).setdefault(
                destination, {"attempts": 0, "history": []}
            )
            previous_state = detail.get("state")
            history = detail.setdefault("history", [])
            history.append(
                {
                    "state": state,
                    "category": category,
                    "reason": safe_reason,
                    "http_status": normalized.status_code,
                    "retryable": normalized.retryable,
                    "retry_disposition": retry_outcome.retry.value,
                    "timestamp": now,
                }
            )
            del history[:-10]
            scheduled_retry = state == "queued" and safe_reason == "Manually queued for retry."
            updated_attempts = (
                int(detail.get("attempts", 0)) if scheduled_retry else max(attempt, int(detail.get("attempts", 0)) + 1)
            )
            detail.update(
                {
                    "state": state,
                    "category": category,
                    "reason": safe_reason,
                    "http_status": normalized.status_code,
                    "retryable": normalized.retryable,
                    "retry_disposition": retry_outcome.retry.value,
                    "attempts": updated_attempts,
                    "updated_at": now,
                    "history": history,
                    "queue_item_id": queue_item_id,
                    "queue_event_type": event_type,
                }
            )
            if (
                state == "success"
                and previous_state == "queued"
                and self.notifier._profile_subscribed("queue_recovery", str(event_entry.get("user", "")))
            ):
                self.task_factory(
                    self.notifier.send_operational_notification(
                        "queue_recovery",
                        "Queued sync recovered",
                        f"A queued {event_type.replace('_', ' ')} update was delivered successfully.",
                    )
                )
            self.save_events()
            self._notify_event_updated(event_entry)
            break

        if household_destination:
            self.update_cowatch_destination(event_id, household_destination, state)
        else:
            # Partner queue entries must not replace the owner's tracker result.
            household_ids = set()
            for event_entry in self.events:
                if event_entry.get("event_id") == event_id:
                    household_ids = {int(key) for key in event_entry.get("cowatch_queue_destinations", {})}
                    break
            overall_state = self.queue.get_event_queue_state(
                event_id,
                tracker=tracker,
                exclude_ids=household_ids,
                empty_state="skipped" if state == "skipped" else "success",
                exclude_household=True,
            )
            self.update_event_tracker_delivery(
                event_id,
                {tracker: overall_state},
                {tracker: {"error": safe_reason} if overall_state == "failed" else {"reason": safe_reason}},
            )

    def register_cowatch_queue(self, event_id: str, queue_item_id: int, destination: str) -> None:
        """Retain the household destination so retry results survive a restart."""
        for event_entry in self.events:
            if event_entry.get("event_id") == event_id:
                event_entry.setdefault("cowatch_queue_destinations", {})[str(queue_item_id)] = destination
                self.save_events()
                self._notify_event_updated(event_entry)
                return

    def update_cowatch_destination(self, event_id: str, destination: str, state: str) -> None:
        """Aggregate household outcomes without losing other profiles' failures."""
        for event_entry in self.events:
            if event_entry.get("event_id") == event_id:
                delivery = event_entry.setdefault("cowatch_delivery", {})
                delivery[destination] = state
                status = aggregate_delivery_states(delivery.values(), household=True)
                self.update_event_cowatch_status(event_id, status, self._delivery_reason(status))
                return

    def update_event_cowatch_status(self, event_id: str, status: str, reason: Optional[str] = None) -> None:
        """Persist the completed outcome of a background Co-Watch sync."""
        for event_entry in self.events:
            if event_entry.get("event_id") == event_id:
                current = event_entry.setdefault("cowatch_status", {})
                current.update(
                    {
                        "status": status,
                        "scheduled": False,
                        "synced": status == "success",
                    }
                )
                if reason:
                    current["reason"] = self.log_manager.sanitize_line(reason)
                self.update_event_tracker_delivery(
                    event_id,
                    {"household": status},
                    {"household": {"error": reason} if reason else {}},
                )
                self.save_events()
                return

    async def record_mirror_delivery(self, event_id: str, mirror_call: Any) -> None:
        """Attach a background media-server mirror result to its source activity event."""
        try:
            result = await mirror_call
        except Exception as exc:
            result = {"status": "failed", "error": str(exc)}
        mirror_results = result.get("results", {}) if isinstance(result, dict) else {}
        failures = mirror_results.get("failed", []) if isinstance(mirror_results, dict) else []
        mirrored = mirror_results.get("mirrored", []) if isinstance(mirror_results, dict) else []
        if isinstance(result, dict) and result.get("status") in {"failed", "error"}:
            state = "partial" if mirrored else "failed"
        elif failures:
            state = "failed" if not mirrored else "partial"
        elif mirrored:
            state = "success"
        else:
            state = "skipped"
        self.update_event_tracker_delivery(event_id, {"media_servers": state}, {"media_servers": result})
