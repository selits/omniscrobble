"""Queue drain, pruning and activity-linked retry HTTP handlers."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, Optional, Protocol

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field, StrictBool

from app.plex_parser import ParsedMedia
from app.services.playback_manager import mask_username_simple
from app.services.queue_manager import DUPLICATE_SENSITIVE_EVENT_TYPES, ELIGIBILITY_MEDIA_KEY
from app.services.result_normalizer import normalize_result

if TYPE_CHECKING:
    from app.clients.simkl_client import SimklClient
    from app.clients.trakt_client import TraktClient
    from app.services.queue_manager import QueueManager
    from app.services.settings_manager import SettingsManager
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
        settings_manager: SettingsManager,
        collection_enabled: bool | Callable[[], bool] | None,
    ) -> Awaitable[dict[str, int]]: ...


class QueuePruneRequest(BaseModel):
    days: Optional[int] = 90


class QueueItemRetryRequest(BaseModel):
    confirm_duplicate_history: StrictBool = False


class QueueItemRepairRequest(BaseModel):
    media_type: Literal["movie", "episode"]
    title: str
    year: Optional[int] = None
    show_title: Optional[str] = None
    show_year: Optional[int] = None
    season: Optional[int] = None
    episode: Optional[int] = None
    ids: dict[str, Any] = Field(default_factory=dict)
    show_ids: dict[str, Any] = Field(default_factory=dict)
    confirm_unchanged: StrictBool = False
    confirm_duplicate_history: StrictBool = False


QueueInspectorStatus = Literal["all", "pending", "processing", "failed", "confirm_required", "repair_required"]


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
    settings_manager: SettingsManager
    collection_enabled: bool | Callable[[], bool] | None = None
    item_allowed: Callable[[dict[str, Any]], bool]
    anilist_client: Any = None
    mal_client: Any = None
    tmdb_client: Any = None

    def list_queue_items(
        self,
        request: Request,
        status: QueueInspectorStatus = "all",
        limit: int = Query(50, ge=1, le=100),
        offset: int = Query(0, ge=0),
    ) -> dict[str, Any]:
        if request.query_params.get("demo") == "true":
            return {"items": [], "has_more": False}
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        try:
            rows = self.queue_mgr.list_inspectable_items(status, limit + 1, offset)
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail="Offline queue is unavailable") from exc
        items = []
        for row in rows[:limit]:
            processing = row["status"] == "processing"
            if not self.item_allowed(row):
                items.append(
                    {
                        "id": row["id"],
                        "label": "Held by privacy policy",
                        "status": "held",
                        "can_retry": False,
                        "can_discard": not processing,
                    }
                )
                continue
            eligibility = row.get(ELIGIBILITY_MEDIA_KEY)
            is_repair_required = (
                row["status"] == "failed"
                and isinstance(eligibility, dict)
                and eligibility.get("failure_class") == "identity_repair_required"
            )
            needs_confirmation = (
                not is_repair_required
                and row["event_type"] in DUPLICATE_SENSITIVE_EVENT_TYPES
                and row["status"] == "failed"
            )
            error = row["last_error"]
            failure = normalize_result({"error": error}) if error else None
            derived_status = (
                "repair_required"
                if is_repair_required
                else ("confirm_required" if needs_confirmation else row["status"])
            )
            items.append(
                {
                    "id": row["id"],
                    "event_id": row["event_id"],
                    "event_type": row["event_type"],
                    "status": derived_status,
                    "retry_count": row["retry_count"],
                    "created_at": row["created_at"],
                    "next_retry_at": self.queue_mgr.next_worker_check_at if row["status"] == "pending" else None,
                    "watched_at": eligibility.get("watched_at") if isinstance(eligibility, dict) else None,
                    "label": row["event_type"].replace("_", " ").capitalize(),
                    "username": mask_username_simple(row["username"]),
                    "last_error": (
                        "Media identity did not match catalog; use Fix Match to repair."
                        if is_repair_required
                        else "The tracker limited the request rate."
                        if failure and failure.status_code == 429
                        else {
                            "transient": "Temporary delivery failure.",
                            "authorization_or_configuration": "Check tracker authentication and configuration.",
                        }.get(failure.category, "Delivery failed; inspect the tracker connection.")
                        if failure
                        else ""
                    ),
                    "can_retry": row["status"] == "failed" and not is_repair_required,
                    "can_repair": is_repair_required,
                    "can_discard": not processing,
                }
            )
        return {"items": items, "has_more": len(rows) > limit}

    def retry_queue_item(self, item_id: int, request: Request, payload: QueueItemRetryRequest) -> dict[str, Any]:
        self._require_live_admin(request)
        return self._retry_item(item_id, payload.confirm_duplicate_history)

    def repair_queue_item(self, item_id: int, request: Request, payload: QueueItemRepairRequest) -> dict[str, Any]:
        """Apply a verified canonical media identity to a failed completion and requeue it."""
        self._require_live_admin(request)
        item = self.queue_mgr.get_item(item_id, include_eligibility=True, include_source_context=True)
        if item is None:
            raise HTTPException(status_code=404, detail="Queue item not found")
        if not self.item_allowed(item):
            raise HTTPException(status_code=409, detail="Queue item is held by privacy policy")

        if payload.media_type == "episode":
            has_ep_ids = bool(payload.ids)
            has_coords = payload.season is not None and payload.episode is not None
            has_show_ref = bool((payload.show_title or "").strip()) or bool(payload.show_ids)
            if not has_ep_ids and (not has_coords or not has_show_ref):
                raise HTTPException(
                    status_code=400,
                    detail="Episode repair requires episode IDs or explicit season, episode, and show title/IDs",
                )

        ids_scope: Literal["auto", "show", "episode"] = (
            "show" if payload.media_type == "episode" and payload.show_ids and not payload.ids else "auto"
        )
        media = ParsedMedia(
            event="media.scrobble",
            username=str(item.get("username") or "default"),
            media_type=payload.media_type,
            title=payload.title,
            year=payload.year,
            show_title=payload.show_title,
            show_year=payload.show_year,
            season=payload.season,
            episode=payload.episode,
            ids=dict(payload.ids or {}),
            show_ids=dict(payload.show_ids or {}),
            ids_scope=ids_scope,
        )
        status = self.queue_mgr.repair_failed_item(
            item_id,
            media=media,
            confirm_unchanged=payload.confirm_unchanged,
            confirm_duplicate_history=payload.confirm_duplicate_history,
        )
        if status == "not_found":
            raise HTTPException(status_code=404, detail="Queue item not found")
        if status == "unsupported":
            raise HTTPException(status_code=400, detail="This queued operation does not support identity repair")
        if status == "not_failed":
            raise HTTPException(status_code=409, detail="Only failed queue items can be repaired")
        if status == "confirmation_required":
            raise HTTPException(
                status_code=409,
                detail="Repairing an uncertain completion may duplicate history; explicit confirmation is required",
            )
        if status == "unchanged_identity":
            raise HTTPException(
                status_code=409,
                detail="Repaired identity matches the rejected payload; update IDs/title or confirm unchanged",
            )
        if status == "missing_watched_at":
            raise HTTPException(
                status_code=409,
                detail="Original watch timestamp is missing; use manual history entry with explicit confirmation",
            )

        updated = self.queue_mgr.get_item(item_id)
        event_id = item.get("event_id")
        event_type = str(updated["event_type"]) if updated else str(item["event_type"])
        if updated and event_id:
            self.record_queue_delivery(
                event_id,
                event_type,
                item_id,
                "queued",
                "Identity repaired and queued for retry.",
                int(updated.get("retry_count", 0)) + 2,
            )
        return {"status": "queued", "event_id": event_id, "queue_item_id": item_id, "event_type": event_type}

    def discard_queue_item(self, item_id: int, request: Request) -> dict[str, Any]:
        self._require_live_admin(request)
        item = self.queue_mgr.get_item(item_id)
        if not item:
            raise HTTPException(status_code=404, detail="Queue item not found")
        if not self.queue_mgr.discard_item(item_id):
            raise HTTPException(status_code=409, detail="Queue item is no longer available to discard")
        if item["event_id"]:
            self.record_queue_delivery(
                item["event_id"],
                item["event_type"],
                item_id,
                "skipped",
                "Discarded from the offline queue.",
                int(item["retry_count"]) + 3,
            )
        return {"status": "discarded", "queue_item_id": item_id}

    def _require_live_admin(self, request: Request) -> None:
        if request.query_params.get("demo") == "true" or not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")

    async def retry_event_delivery(self, event_id: str, request: Request) -> dict[str, Any]:
        """Retry one failed queued destination operation linked to an activity event."""
        self._require_live_admin(request)
        try:
            payload = await request.json()
            queue_item_id = int(payload.get("queue_item_id"))
            confirm_duplicate_history = payload.get("confirm_duplicate_history") is True
        except (ValueError, TypeError, AttributeError):
            raise HTTPException(status_code=400, detail="A valid queue_item_id is required")

        return self._retry_item(queue_item_id, confirm_duplicate_history, event_id=event_id)

    def _retry_item(
        self, queue_item_id: int, confirm_duplicate_history: bool, *, event_id: str | None = None
    ) -> dict[str, Any]:
        item = self.queue_mgr.get_item(queue_item_id, include_eligibility=True, include_source_context=True)
        if item is None or (event_id is not None and item["event_id"] != event_id):
            detail = "Failed queue item was not found for this activity event" if event_id else "Queue item not found"
            raise HTTPException(status_code=404, detail=detail)
        if not self.item_allowed(item):
            raise HTTPException(status_code=409, detail="Queue item is held by privacy policy")

        event_id = item["event_id"]
        status = self.queue_mgr.retry_failed_item(queue_item_id, event_id, confirm_duplicate_history)
        if status == "not_found":
            raise HTTPException(status_code=404, detail="Failed queue item was not found for this activity event")
        if status == "not_failed":
            raise HTTPException(status_code=409, detail="Only failed queue items can be retried")
        if status == "confirmation_required":
            raise HTTPException(
                status_code=409, detail="Retry may duplicate watch history; explicit confirmation is required"
            )
        if status == "repair_required":
            raise HTTPException(
                status_code=409, detail="Media identity did not match catalog; repair the match before retrying"
            )
        if status == "unsupported":
            raise HTTPException(status_code=400, detail="This queued operation does not support manual retry")
        if status == "not_retryable":
            raise HTTPException(
                status_code=409,
                detail="This failure is not transient; fix the integration or credentials before retrying",
            )

        item = self.queue_mgr.get_item(queue_item_id)
        if item and event_id:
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
        live_collection_enabled = (
            self.settings_manager.is_sync_collection_enabled
            if self.collection_enabled is None
            else self.collection_enabled
        )
        extra_clients: dict[str, Any] = {}
        if self.anilist_client is not None:
            extra_clients["anilist_client"] = self.anilist_client
        if self.mal_client is not None:
            extra_clients["mal_client"] = self.mal_client
        if self.tmdb_client is not None:
            extra_clients["tmdb_client"] = self.tmdb_client
        res = await self.process_queue(
            self.trakt,
            self.queue_mgr,
            user_mgr=self.user_mgr,
            on_result=self.record_queue_delivery,
            simkl_client=self.simkl,
            eligibility_policy=self.eligibility_policy,
            settings_manager=self.settings_manager,
            collection_enabled=live_collection_enabled,
            **extra_clients,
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
    ("/api/queue/items", "list_queue_items", ["GET"]),
    ("/api/queue/items/{item_id}/retry", "retry_queue_item", ["POST"]),
    ("/api/queue/items/{item_id}/repair", "repair_queue_item", ["POST"]),
    ("/api/queue/items/{item_id}", "discard_queue_item", ["DELETE"]),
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
