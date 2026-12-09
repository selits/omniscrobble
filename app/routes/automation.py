"""Automation rules, previews and review-decision HTTP handlers."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone, tzinfo
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app.plex_parser import ParsedMedia
from app.routes.ingestion import ProcessMediaEvent
from app.services.atomic_writer import atomic_write_json
from app.services.automation_review import REVIEW_EVIDENCE_KEY, REVIEW_MEDIA_EXCLUDED_FIELDS, ReviewEvidence
from app.services.automation_rules import AutomationRuleError, AutomationRulesManager
from app.services.decision_trace import make_trace_step
from app.services.eligibility import OBSERVATION_EXCLUDED_REASON, EligibilityPolicy
from app.services.retained_activity import ActivityProjection


class AutomationEvaluationRequest(BaseModel):
    event: dict[str, Any]


class AutomationRulesPreviewRequest(BaseModel):
    rules: list[dict[str, Any]]
    event: dict[str, Any]


class AutomationReviewDecision(BaseModel):
    decision: str


@dataclass(kw_only=True)
class AutomationHandlers:
    automation_rules_mgr: AutomationRulesManager
    recent_events: deque[dict[str, Any]]
    EVENTS_FILE: Path
    now: Callable[[tzinfo | None], datetime]
    save_recent_events: Callable[[], None]
    is_admin_request: Callable[[Request], bool]
    process_media_event: ProcessMediaEvent
    check_review_media: Callable[[ParsedMedia], tuple[bool, str]]
    project_activity: ActivityProjection
    observation_policy: EligibilityPolicy | None = None

    def get_automation_rules(self, request: Request) -> dict[str, Any]:
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Admin access is required to view automation rules.")
        return {
            "rules": self.automation_rules_mgr.list_rules(),
            "default_action": "allow",
            "precedence": "lowest numeric priority first; ties use saved order",
        }

    def replace_automation_rules(self, payload: list[dict[str, Any]], request: Request) -> dict[str, Any]:
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Admin access is required to change automation rules.")
        try:
            rules = self.automation_rules_mgr.replace_rules(payload)
        except AutomationRuleError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"status": "saved", "rules": rules, "default_action": "allow"}

    def evaluate_automation_rules(self, payload: AutomationEvaluationRequest, request: Request) -> dict[str, Any]:
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Admin access is required to evaluate automation rules.")
        return self.automation_rules_mgr.evaluate(payload.event)

    def preview_automation_rules(self, payload: AutomationRulesPreviewRequest, request: Request) -> dict[str, Any]:
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Admin access is required to preview automation rules.")
        try:
            proposed = AutomationRulesManager.validate_rules(payload.rules)
        except AutomationRuleError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        current_result = self.automation_rules_mgr.evaluate(payload.event)
        proposed_result = self.automation_rules_mgr.evaluate_rules(payload.event, proposed)
        return {
            "current": current_result,
            "proposed": proposed_result,
            "decision_changes": current_result.get("decision") != proposed_result.get("decision"),
            "writes_applied": False,
        }

    def list_automation_review_events(self, request: Request) -> dict[str, Any]:
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Admin access is required to view the review queue.")
        pending_events = [
            event
            for event in self.recent_events
            if event.get("review_status") == "pending" and event.get("review_payload")
        ]
        pending = [
            {
                "event_id": event.get("event_id"),
                "timestamp": event.get("timestamp"),
                "user": event.get("user"),
                "server": event.get("server"),
                "event": event.get("event"),
                "title": event.get("title"),
                "type": event.get("type"),
                "rule_evaluation": event.get("rule_evaluation"),
            }
            for event in self.project_activity(pending_events)
        ]
        return {"pending": pending, "total": len(pending)}

    async def decide_automation_review(
        self, event_id: str, payload: AutomationReviewDecision, request: Request
    ) -> dict[str, Any]:
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Admin access is required to resolve review events.")
        decision = str(payload.decision or "").lower().strip()
        if decision not in {"approve", "reject"}:
            raise HTTPException(status_code=400, detail="Decision must be approve or reject.")
        target_event = next((event for event in self.recent_events if event.get("event_id") == event_id), None)
        if not target_event or target_event.get("review_status") != "pending" or not target_event.get("review_payload"):
            raise HTTPException(status_code=404, detail="Pending review event not found.")
        if not self.project_activity([target_event]):
            raise HTTPException(status_code=404, detail="Pending review event not found.")
        if decision == "reject":
            target_event["review_status"] = "rejected"
            target_event.pop(REVIEW_EVIDENCE_KEY, None)
            target_event["reviewed_at"] = self.now(timezone.utc).isoformat()
            target_event["action"] = "review_rejected"
            target_event["result_status"] = "ignored"
            existing_trace = target_event.get("decision_trace")
            if isinstance(existing_trace, list) and existing_trace:
                rejected_step = make_trace_step("delivery", "skip", "Rejected by administrator")
                for idx, step in enumerate(existing_trace):
                    if isinstance(step, dict) and step.get("gate") == "delivery":
                        existing_trace[idx] = rejected_step
                        break
                else:
                    existing_trace.append(rejected_step)
            self.save_recent_events()
            return {"status": "rejected", "event_id": event_id}
        try:
            saved = target_event["review_payload"]
            media = ParsedMedia.model_validate(
                {key: value for key, value in saved.items() if key not in REVIEW_MEDIA_EXCLUDED_FIELDS}
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Stored review event cannot be reconstructed safely.") from exc
        entrypoint = media.server_type
        if REVIEW_EVIDENCE_KEY in target_event:
            try:
                evidence = ReviewEvidence.model_validate(target_event[REVIEW_EVIDENCE_KEY])
            except ValueError as exc:
                raise HTTPException(status_code=409, detail="The saved review evidence cannot be used.") from exc
            media = evidence.apply(media)
            entrypoint = evidence.entrypoint
        media._requires_filter_evidence = True
        if self.observation_policy is not None and not self.observation_policy.admits_observation(media, entrypoint):
            raise HTTPException(status_code=409, detail=OBSERVATION_EXCLUDED_REASON)
        if not self.check_review_media(media)[0]:
            raise HTTPException(
                status_code=409, detail="Approval is held by current media rules or missing filter evidence."
            )
        # Claim synchronously before dispatch yields; a second approval cannot pass pending.
        target_event["review_status"] = "processing"
        try:
            atomic_write_json(self.EVENTS_FILE, list(self.recent_events))
            replay_result = await self.process_media_event(media, endpoint_name=entrypoint, skip_automation_rules=True)
        except BaseException:
            target_event["review_status"] = "pending"
            self.save_recent_events()
            raise
        target_event["review_status"] = "approved"
        target_event.pop(REVIEW_EVIDENCE_KEY, None)
        target_event["reviewed_at"] = self.now(timezone.utc).isoformat()
        target_event["approved_event_id"] = replay_result.get("event_id")
        target_event["action"] = "review_approved"
        target_event["result_status"] = "approved"
        existing_trace = target_event.get("decision_trace")
        if isinstance(existing_trace, list) and existing_trace:
            approved_step = make_trace_step("delivery", "pass", "Approved by administrator")
            for idx, step in enumerate(existing_trace):
                if isinstance(step, dict) and step.get("gate") == "delivery":
                    existing_trace[idx] = approved_step
                    break
            else:
                existing_trace.append(approved_step)
        self.save_recent_events()
        return {"status": "approved", "event_id": event_id, "result": replay_result}


_ROUTES = (
    ("/api/automation/rules", "get_automation_rules", ["GET"]),
    ("/api/automation/rules", "replace_automation_rules", ["PUT"]),
    ("/api/automation/rules/evaluate", "evaluate_automation_rules", ["POST"]),
    ("/api/automation/rules/preview", "preview_automation_rules", ["POST"]),
    ("/api/automation/review", "list_automation_review_events", ["GET"]),
    ("/api/automation/review/{event_id}", "decide_automation_review", ["POST"]),
)


def create_router(handlers: Mapping[str, Callable[..., Any]]) -> APIRouter:
    required = {name for _, name, _ in _ROUTES}
    missing = sorted(required - handlers.keys())
    if missing:
        raise ValueError(f"Missing automation route handlers: {', '.join(missing)}")
    router = APIRouter()
    for path, name, methods in _ROUTES:
        router.add_api_route(path, handlers[name], methods=methods, name=name, response_model=None)
    return router
