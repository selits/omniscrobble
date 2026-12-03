"""Queue drain, pruning and activity-linked retry HTTP handlers."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Optional, Protocol

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

if TYPE_CHECKING:
    from app.clients.simkl_client import SimklClient
    from app.clients.trakt_client import TraktClient
    from app.services.queue_manager import QueueManager
    from app.services.user_manager import UserClientManager
QueueDelivery = Callable[[str, str, int, str, str, int], None]


class ProcessQueue(Protocol):
    def __call__(
        self,
        trakt_client: TraktClient,
        queue_mgr: QueueManager,
        *,
        user_mgr: UserClientManager,
        on_result: QueueDelivery,
        simkl_client: SimklClient,
        eligibility_policy: Any,
    ) -> Awaitable[dict[str, int]]: ...


class QueuePruneRequest(BaseModel):
    days: Optional[int] = 90


@dataclass(kw_only=True)
class QueueHandlers:
    queue_mgr: QueueManager
    trakt: TraktClient
    simkl: SimklClient
    user_mgr: UserClientManager
    is_admin_request: Callable[[Request], bool]
    process_queue: ProcessQueue
    record_queue_delivery: QueueDelivery
    eligibility_policy: Any

    async def retry_event_delivery(self, event_id: str, request: Request) -> dict[str, Any]:
        """Retry one failed queued destination operation linked to an activity event."""
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        try:
            payload = await request.json()
            queue_item_id = int(payload.get("queue_item_id"))
            confirm_duplicate_history = payload.get("confirm_duplicate_history") is True
        except (ValueError, TypeError, AttributeError):
            raise HTTPException(status_code=400, detail="A valid queue_item_id is required")

        status = self.queue_mgr.retry_failed_item(queue_item_id, event_id, confirm_duplicate_history)
        if status == "not_found":
            raise HTTPException(status_code=404, detail="Failed queue item was not found for this activity event")
        if status == "not_failed":
            raise HTTPException(status_code=409, detail="Only failed queue items can be retried")
        if status == "confirmation_required":
            raise HTTPException(
                status_code=409, detail="Retry may duplicate watch history; explicit confirmation is required"
            )
        if status == "unsupported":
            raise HTTPException(status_code=400, detail="This queued operation does not support manual retry")
        if status == "not_retryable":
            raise HTTPException(
                status_code=409,
                detail="This failure is not transient; fix the integration or credentials before retrying",
            )

        item = self.queue_mgr.get_item(queue_item_id)
        if item:
            self.record_queue_delivery(
                event_id,
                item["event_type"],
                queue_item_id,
                "queued",
                "Manually queued for retry.",
                int(item.get("retry_count", 0)) + 2,
            )
        return {"status": "queued", "event_id": event_id, "queue_item_id": queue_item_id}

    async def trigger_queue_retry(self, request: Request) -> dict[str, Any]:
        if request.query_params.get("demo") == "true":
            return {"status": "ok", "result": {}, "pending_count": 0}
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        res = await self.process_queue(
            self.trakt,
            self.queue_mgr,
            user_mgr=self.user_mgr,
            on_result=self.record_queue_delivery,
            simkl_client=self.simkl,
            eligibility_policy=self.eligibility_policy,
        )
        return {"status": "ok", "result": res, "pending_count": self.queue_mgr.get_pending_count()}

    def trigger_queue_clear(self, request: Request) -> dict[str, Any]:
        if request.query_params.get("demo") == "true":
            return {"status": "ok", "pending_count": 0}
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        self.queue_mgr.clear_queue()
        return {"status": "ok", "pending_count": 0}

    def trigger_queue_prune(self, request: Request, payload: Optional[QueuePruneRequest] = None) -> dict[str, Any]:
        """Prune completed and old failed records from the offline retry queue."""
        if request.query_params.get("demo") == "true":
            return {"status": "ok", "pruned": 0, "retention_days": 90}
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        retention_days = payload.days if payload and payload.days is not None else 90
        pruned = self.queue_mgr.prune_queue(days=retention_days)
        return {"status": "ok", "pruned": pruned, "retention_days": retention_days}


_ROUTES = (
    ("/api/events/{event_id}/retry", "retry_event_delivery", ["POST"]),
    ("/api/queue/retry", "trigger_queue_retry", ["POST"]),
    ("/api/queue/clear", "trigger_queue_clear", ["POST"]),
    ("/api/queue/prune", "trigger_queue_prune", ["POST"]),
)


def create_router(handlers: Mapping[str, Callable[..., Any]]) -> APIRouter:
    required = {name for _, name, _ in _ROUTES}
    missing = sorted(required - handlers.keys())
    if missing:
        raise ValueError(f"Missing queue route handlers: {', '.join(missing)}")
    router = APIRouter()
    for path, name, methods in _ROUTES:
        router.add_api_route(path, handlers[name], methods=methods, name=name, response_model=None)
    return router
