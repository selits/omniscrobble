"""Recovery and explicit connection-test HTTP routes."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timezone
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.routes.acquisition import ArrTestConnectionRequest
from app.routes.reconciliation import MediaServerTestConnectionRequest

if TYPE_CHECKING:
    from app.services.demo_manager import DemoManager
    from app.services.recovery_diagnostics import RecoveryDiagnostics


router = APIRouter(tags=["Recovery"])


class RecoveryConnectionTestRequest(BaseModel):
    integration: str


class BetaSelfTestRequest(BaseModel):
    integration: str = "all"


@router.get("/api/health/recovery", response_model=None)
async def get_recovery_health(request: Request) -> Any:
    """Return a read-only, secret-free recovery snapshot."""
    handler = getattr(request.app.state, "recovery_health_handler", None)
    if handler is None:
        raise HTTPException(status_code=503, detail="Recovery checks are unavailable")
    return await handler(request)


@router.post("/api/health/recovery/test", response_model=None)
async def test_recovery_connection(payload: RecoveryConnectionTestRequest, request: Request) -> Any:
    """Explicitly test one configured integration."""
    handler = getattr(request.app.state, "recovery_connection_test_handler", None)
    if handler is None:
        raise HTTPException(status_code=503, detail="Recovery checks are unavailable")
    return await handler(payload, request)


@router.get("/api/diagnostics/bundle", response_model=None)
async def get_diagnostics_bundle(request: Request) -> Any:
    """Download a read-only, redacted, Incognito-filtered diagnostic support bundle."""
    handler = getattr(request.app.state, "diagnostics_bundle_handler", None)
    if handler is None:
        raise HTTPException(status_code=503, detail="Diagnostic bundle export is unavailable")
    return await handler(request)


@router.post("/api/diagnostics/self-test", response_model=None)
async def run_beta_self_test(payload: BetaSelfTestRequest, request: Request) -> Any:
    """Run non-destructive smoke-test diagnostics for Community Beta integrations."""
    handler = getattr(request.app.state, "beta_self_test_handler", None)
    if handler is None:
        raise HTTPException(status_code=503, detail="Beta self-test diagnostics are unavailable")
    return await handler(payload, request)


@dataclass(kw_only=True)
class RecoveryHandlers:
    diagnostics: RecoveryDiagnostics
    is_admin_request: Callable[[Request], bool]
    get_multi_trackers_status: Callable[[Request], Awaitable[Any]]
    test_sync_connection: Callable[[MediaServerTestConnectionRequest, Request], Awaitable[Any]]
    test_arr_connection: Callable[[ArrTestConnectionRequest, Request], Awaitable[Any]]
    test_notification_channel: Callable[[str, Request], Awaitable[Any]]
    demo_mgr: DemoManager | None = None

    async def get_recovery_health(self, request: Request) -> dict[str, Any]:
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        return self.diagnostics.recovery_health()

    async def get_diagnostics_bundle(self, request: Request) -> JSONResponse:
        if request.query_params.get("demo") == "true":
            if self.demo_mgr is not None:
                bundle = self.demo_mgr.get_demo_diagnostics_bundle(app_version=self.diagnostics.APP_VERSION)
            else:
                bundle = {"bundle_version": 1, "demo": True, "runtime": {"app_version": self.diagnostics.APP_VERSION}}
            return JSONResponse(
                content=bundle,
                headers={
                    "Content-Disposition": 'attachment; filename="omniscrobble-diagnostics-demo.json"',
                    "Cache-Control": "no-store",
                },
            )
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        bundle = self.diagnostics.diagnostic_bundle()
        stamp = self.diagnostics.now(timezone.utc).strftime("%Y%m%d-%H%M%SZ")
        return JSONResponse(
            content=bundle,
            headers={
                "Content-Disposition": f'attachment; filename="omniscrobble-diagnostics-{stamp}.json"',
                "Cache-Control": "no-store",
            },
        )

    async def get_token_health(self, request: Request) -> dict[str, Any]:
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        return await self.diagnostics.token_health()

    async def run_beta_self_test(self, payload: BetaSelfTestRequest, request: Request) -> dict[str, Any]:
        """Run non-destructive Community Beta integration smoke tests (admin-only)."""
        if request.query_params.get("demo") == "true":
            checked_at = self.diagnostics.now(timezone.utc).isoformat()
            names = self.diagnostics.BETA_SELF_TEST_INTEGRATIONS
            target = payload.integration.strip().lower() or "all"
            if target != "all" and target not in names:
                raise HTTPException(status_code=400, detail=f"Unsupported beta self-test target: {payload.integration}")
            selected = names if target == "all" else (target,)
            return {
                "checked_at": checked_at,
                "target": target,
                "summary": {
                    "verified_ready": len(selected),
                    "partial": 0,
                    "not_configured": 0,
                    "failed": 0,
                },
                "results": [
                    {
                        "integration": name,
                        "verdict": "verified_ready",
                        "checks": [
                            {"name": "configuration", "status": "pass", "detail": "Demo mode configured."},
                            {"name": "auth_connection", "status": "pass", "detail": "Demo connection verified."},
                            {"name": "metadata_read", "status": "pass", "detail": "Demo metadata readable."},
                        ],
                    }
                    for name in selected
                ],
            }
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")

        async def _probe_media_server(server: str) -> dict[str, Any]:
            res = await self.test_sync_connection(MediaServerTestConnectionRequest(server=server), request)
            return res if isinstance(res, dict) else {"status": "failed", "message": "Unexpected response."}

        try:
            return await self.diagnostics.run_beta_self_test(
                payload.integration,
                test_media_server=_probe_media_server,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    async def test_recovery_connection(
        self, payload: RecoveryConnectionTestRequest, request: Request
    ) -> dict[str, Any]:
        """Explicitly test one configured integration and return a redacted result."""
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        integration = payload.integration.strip().lower()
        notification_channel = integration.removeprefix("notification:")
        is_notification_test = integration.startswith("notification:")
        if not is_notification_test and integration not in {
            "plex",
            "jellyfin",
            "emby",
            "sonarr",
            "radarr",
            "overseerr",
            "trackers",
        }:
            raise HTTPException(status_code=400, detail="Unsupported integration")
        if is_notification_test and notification_channel not in {
            "discord",
            "telegram",
            "ntfy",
            "pushover",
            "gotify",
            "matrix",
        }:
            raise HTTPException(status_code=400, detail="Unsupported notification channel")
        try:
            if is_notification_test:
                if not self.diagnostics.notifier.get_status().get(notification_channel):
                    return {
                        "integration": integration,
                        "status": "failed",
                        "message": "This notification channel is no longer configured. Review notification settings.",
                        "checked_at": self.diagnostics.now(timezone.utc).isoformat(),
                    }
                result = await self.test_notification_channel(notification_channel, request)
            elif integration == "trackers":
                tracker_status = await self.get_multi_trackers_status(request)
                tracker_rows = tracker_status.get("trackers", {}) if isinstance(tracker_status, dict) else {}
                enabled_rows = [row for row in tracker_rows.values() if isinstance(row, dict) and row.get("enabled")]
                failed_states = {"error", "failed", "unreachable", "unauthorized", "not_authenticated"}
                tracker_checks_passed = bool(enabled_rows) and all(
                    (row.get("authenticated") is True or row.get("configured") is True or row.get("connected") is True)
                    and str(row.get("status", "")).lower() not in failed_states
                    for row in enabled_rows
                )
                result = {
                    "status": "connected" if tracker_checks_passed else "failed",
                    "success": tracker_checks_passed,
                }
            elif integration in {"plex", "jellyfin", "emby"}:
                result = await self.test_sync_connection(MediaServerTestConnectionRequest(server=integration), request)
            elif integration in {"sonarr", "radarr", "overseerr"}:
                result = await self.test_arr_connection(ArrTestConnectionRequest(app=integration), request)
        except HTTPException:
            return {
                "integration": integration,
                "status": "failed",
                "message": "Connection test could not complete. Review the integration settings.",
                "checked_at": self.diagnostics.now(timezone.utc).isoformat(),
            }
        except Exception:
            self.diagnostics.logger.warning("Recovery connection test failed for %s", integration)
            return {
                "integration": integration,
                "status": "failed",
                "message": "Connection test could not complete. Review the integration settings.",
                "checked_at": self.diagnostics.now(timezone.utc).isoformat(),
            }
        connected = (
            isinstance(result, dict)
            and (
                result.get("status") == "connected"
                or ((is_notification_test or integration == "trackers") and result.get("success") is True)
            )
        ) or (isinstance(result, JSONResponse) and result.status_code < 300)
        self.diagnostics.compatibility_mgr.record_integration_check(
            integration,
            "connected" if connected else "failed",
            result.get("version") if isinstance(result, dict) else None,
        )
        return {
            "integration": integration,
            "status": "connected" if connected else "failed",
            "message": "Service responded successfully."
            if connected
            else "Service did not respond successfully. Review its address, credentials, and availability.",
            "checked_at": self.diagnostics.now(timezone.utc).isoformat(),
        }
