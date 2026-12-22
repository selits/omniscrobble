"""Admin-only CRUD HTTP routes for persistent catalog match overrides."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.services.match_override_manager import MatchOverrideError

if TYPE_CHECKING:
    from app.services.demo_manager import DemoManager
    from app.services.match_override_manager import MatchOverrideManager


class MatchOverrideCreateRequest(BaseModel):
    media_type: str
    match_title: str
    server_type: str = "any"
    match_year: Optional[int] = None
    show_rating_key: Optional[str] = None
    ids: dict[str, Any] = Field(default_factory=dict)
    ids_scope: Optional[str] = None
    override_title: Optional[str] = None
    override_show_year: Optional[int] = None
    override_year: Optional[int] = None
    notes: str = ""

    model_config = {"extra": "ignore"}


@dataclass(kw_only=True)
class MatchOverrideHandlers:
    match_override_mgr: MatchOverrideManager
    demo_mgr: DemoManager
    is_admin_request: Callable[[Request], bool]

    def list_match_overrides(self, request: Request) -> dict[str, Any]:
        if request.query_params.get("demo") == "true":
            demo_items = self.demo_mgr.get_demo_match_overrides()
            return {"overrides": demo_items, "total": len(demo_items)}
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        items = self.match_override_mgr.list_overrides()
        return {"overrides": items, "total": len(items)}

    def upsert_match_override(self, payload: MatchOverrideCreateRequest, request: Request) -> dict[str, Any]:
        if request.query_params.get("demo") == "true":
            return {
                "status": "saved",
                "override": {
                    "id": "demo-override-new",
                    "media_type": payload.media_type,
                    "server_type": payload.server_type,
                    "match_title": payload.match_title,
                    "match_year": payload.match_year,
                    "show_rating_key": payload.show_rating_key,
                    "ids": dict(payload.ids or {}),
                    "ids_scope": payload.ids_scope or ("show" if payload.media_type == "episode" else "auto"),
                    "override_title": payload.override_title,
                    "override_show_year": payload.override_show_year,
                    "override_year": payload.override_year,
                    "notes": payload.notes,
                    "hit_count": 0,
                },
            }
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        try:
            saved = self.match_override_mgr.upsert_override(
                media_type=payload.media_type,
                match_title=payload.match_title,
                server_type=payload.server_type,
                match_year=payload.match_year,
                show_rating_key=payload.show_rating_key,
                ids=payload.ids,
                ids_scope=payload.ids_scope,
                override_title=payload.override_title,
                override_show_year=payload.override_show_year,
                override_year=payload.override_year,
                notes=payload.notes,
            )
        except MatchOverrideError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"status": "saved", "override": saved}

    def delete_match_override(self, override_id: str, request: Request) -> dict[str, Any]:
        if request.query_params.get("demo") == "true":
            return {"status": "deleted", "id": override_id}
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        deleted = self.match_override_mgr.delete_override(override_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Match override not found")
        return {"status": "deleted", "id": override_id}


_ROUTES = (
    ("/api/match-overrides", "list_match_overrides", ["GET"]),
    ("/api/match-overrides", "upsert_match_override", ["POST"]),
    ("/api/match-overrides/{override_id}", "delete_match_override", ["DELETE"]),
)


def create_router(handlers: Mapping[str, Callable[..., Any]]) -> APIRouter:
    required = {name for _, name, _ in _ROUTES}
    missing = sorted(required - handlers.keys())
    if missing:
        raise ValueError(f"Missing match override route handlers: {', '.join(missing)}")
    router = APIRouter()
    for path, name, methods in _ROUTES:
        router.add_api_route(path, handlers[name], methods=methods, name=name, response_model=None)
    return router
