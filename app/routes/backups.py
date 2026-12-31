"""Backup, local snapshot retention and staged restore HTTP handlers."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

from fastapi import APIRouter, Header, HTTPException, Request, Response

from app.routes.route_binding import RouteSpec, create_bound_router
from app.services.backup_manifest import read_backup_upload

if TYPE_CHECKING:
    from app.services.backup_manager import BackupManager

_ROUTES: tuple[RouteSpec, ...] = (
    ("/api/backup", "export_backup", ("GET",), {}),
    ("/api/backup/snapshots", "list_backup_snapshots", ("GET",), {}),
    ("/api/backup/snapshots", "create_backup_snapshot", ("POST",), {}),
    ("/api/restore/preview", "preview_backup_restore", ("POST",), {}),
    ("/api/restore", "import_backup", ("POST",), {}),
)


@dataclass(kw_only=True)
class BackupHandlers:
    """Admin-gated HTTP handlers delegating backup and restore work to BackupManager."""

    backup_mgr: BackupManager
    is_admin_request: Callable[[Request], bool]

    async def _read_and_stage_restore(
        self, request: Request
    ) -> tuple[dict[str, bytes], dict[str, Any] | None, list[str], dict[str, Path]]:
        contents, form_passphrase = await read_backup_upload(request, self.backup_mgr.max_archive_bytes)
        passphrase = (
            form_passphrase
            or request.headers.get("x-backup-passphrase")
            or self.backup_mgr.config.CONFIG_ENCRYPTION_KEY
        )
        return await asyncio.to_thread(self.backup_mgr.stage_restore, contents, passphrase)

    async def export_backup(
        self, request: Request, passphrase: Annotated[str | None, Header(alias="X-Backup-Passphrase")] = None
    ) -> Response:
        """Download a zip archive containing server configuration, tokens, and databases.

        If the x-backup-passphrase header or CONFIG_ENCRYPTION_KEY is provided,
        encrypts the archive with AES-256-GCM.
        """
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")

        if "passphrase" in request.query_params:
            raise HTTPException(status_code=400, detail="Send the backup passphrase in the X-Backup-Passphrase header.")

        payload, media_type, filename = await asyncio.to_thread(
            self.backup_mgr.build_backup_bytes, passphrase=passphrase
        )
        return Response(
            content=payload,
            media_type=media_type,
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    async def list_backup_snapshots(self, request: Request) -> dict[str, Any]:
        """List locally retained backup snapshots without exposing their contents."""
        if request.query_params.get("demo") == "true":
            return {
                "snapshots": [],
                "retention_count": 5,
                "schedule": {
                    "enabled": False,
                    "interval_hours": 24,
                    "retention_count": 5,
                    "encrypted_by_default": False,
                    "last_run_at": None,
                    "last_status": "idle",
                    "last_created": None,
                    "last_error": None,
                    "next_run_at": None,
                },
            }
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        return self.backup_mgr.list_snapshots()

    async def create_backup_snapshot(
        self,
        request: Request,
        passphrase: Annotated[str | None, Header(alias="X-Backup-Passphrase")] = None,
    ) -> dict[str, Any]:
        """Create a local backup and apply the configured bounded retention count."""
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        if "passphrase" in request.query_params:
            raise HTTPException(status_code=400, detail="Send the backup passphrase in the X-Backup-Passphrase header.")
        return await asyncio.to_thread(self.backup_mgr.create_snapshot, passphrase=passphrase)

    async def preview_backup_restore(self, request: Request) -> dict[str, Any]:
        """Validate an uploaded backup and report what would be replaced or preserved."""
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        files, manifest, warnings, _ = await self._read_and_stage_restore(request)
        return self.backup_mgr.preview_restore(files, manifest, warnings)

    async def import_backup(self, request: Request) -> dict[str, Any]:
        """Restore server configuration and tokens from an uploaded zip or encrypted backup."""
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        files, _, _, targets = await self._read_and_stage_restore(request)
        digest = await asyncio.to_thread(self.backup_mgr.content_digest, files)
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        return await self.backup_mgr.execute_restore_workflow(files, targets, digest)


def create_router(handlers: Mapping[str, Callable[..., Any]]) -> APIRouter:
    return create_bound_router(handlers, _ROUTES, "backup")
