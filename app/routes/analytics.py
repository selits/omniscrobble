"""Analytics summary and export HTTP handlers and route bindings."""

from __future__ import annotations

import csv
import datetime
import io
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import timezone
from typing import TYPE_CHECKING, Any, Optional

from fastapi import APIRouter, HTTPException, Request, Response

from app.routes.route_binding import RouteSpec, create_bound_router

if TYPE_CHECKING:
    from app.config import Config
    from app.services.analytics_manager import AnalyticsManager
    from app.services.dashboard_auth_manager import DashboardPrincipal

_ROUTES: tuple[RouteSpec, ...] = (
    ("/api/analytics/summary", "get_analytics_summary", ("GET",), {}),
    ("/api/analytics/wrapped", "get_analytics_wrapped", ("GET",), {}),
    ("/api/analytics/export", "export_analytics", ("GET",), {}),
)


@dataclass(kw_only=True)
class AnalyticsHandlers:
    """Viewing analytics summary and CSV/JSON export HTTP handlers."""

    config: type[Config]
    analytics_mgr: AnalyticsManager
    get_dashboard_principal: Callable[[Request], DashboardPrincipal | None]
    is_admin_request: Callable[[Request], bool]
    now: Callable[..., datetime.datetime]
    get_allowed_users: Callable[[], list[str]] | None = None

    async def get_analytics_summary(
        self,
        request: Request,
        period: str = "all",
        demo: bool = False,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        profile: Optional[str] = None,
        media_type: Optional[str] = None,
        server: Optional[str] = None,
        tracker: Optional[str] = None,
        viewing: Optional[str] = None,
    ) -> dict[str, Any]:
        """Retrieve viewing analytics metrics across a given time window (all, year, month, week)."""
        is_demo = demo or request.query_params.get("demo") == "true"
        principal = self.get_dashboard_principal(request)
        is_admin = bool(principal and principal.role == "admin")
        profile_username = principal.username if principal and principal.role == "member" else None
        if is_admin and profile:
            allowed_users = (
                self.get_allowed_users() if self.get_allowed_users is not None else self.config.PLEX_ALLOWED_USERS
            )
            configured = {name.casefold(): name for name in allowed_users}
            if configured and profile.casefold() not in configured:
                raise HTTPException(status_code=400, detail="profile must be one of the configured media profiles.")
            profile_username = configured.get(profile.casefold(), profile) if configured else profile

        def parse_summary_date(value: Optional[str], field: str) -> Optional[datetime.date]:
            if not value:
                return None
            try:
                return datetime.date.fromisoformat(value)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=f"{field} must use YYYY-MM-DD.") from exc

        summary_start = parse_summary_date(start_date, "start_date")
        summary_end = parse_summary_date(end_date, "end_date")
        if summary_start and summary_end and summary_start > summary_end:
            raise HTTPException(status_code=400, detail="start_date must not be after end_date.")
        summary: dict[str, Any] = self.analytics_mgr.get_summary(
            period=period,
            demo=is_demo,
            is_admin=is_admin,
            profile_username=profile_username,
            start_date=summary_start,
            end_date=summary_end,
            media_type_filter=media_type,
            server_filter=server,
            tracker_filter=tracker,
            viewing_filter=viewing,
        )
        return summary

    async def get_analytics_wrapped(
        self,
        request: Request,
        period: str = "month",
        year: Optional[int] = None,
        month: Optional[int] = None,
        profile: Optional[str] = None,
        demo: bool = False,
    ) -> dict[str, Any]:
        """Retrieve a privacy-shielded Monthly or Annual 'Wrapped' viewing summary."""
        is_demo = demo or request.query_params.get("demo") == "true"
        principal = self.get_dashboard_principal(request)
        if not is_demo and principal is None:
            raise HTTPException(status_code=401, detail="Unauthorized: Sign in to view Wrapped summaries.")
        is_admin = bool(principal and principal.role == "admin")
        profile_username = principal.username if principal and principal.role == "member" else None
        if is_admin and profile:
            allowed_users = (
                self.get_allowed_users() if self.get_allowed_users is not None else self.config.PLEX_ALLOWED_USERS
            )
            configured = {name.casefold(): name for name in allowed_users}
            if configured and profile.casefold() not in configured:
                raise HTTPException(status_code=400, detail="profile must be one of the configured media profiles.")
            profile_username = configured.get(profile.casefold(), profile) if configured else profile
        try:
            return self.analytics_mgr.get_wrapped_summary(
                period=period,
                year=year,
                month=month,
                profile_username=profile_username,
                is_admin=is_admin,
                demo=is_demo,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    async def export_analytics(
        self,
        request: Request,
        format: str = "json",
        kind: str = "activity",
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        profile: Optional[str] = None,
        media_type: Optional[str] = None,
        server: Optional[str] = None,
        tracker: Optional[str] = None,
        viewing: Optional[str] = None,
    ) -> Response:
        """Export filtered activity or dashboard-consistent analytics as CSV or versioned JSON."""
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required to export analytics")
        export_format = str(format).strip().lower()
        export_kind = str(kind).strip().lower()
        if export_format not in {"csv", "json"} or export_kind not in {"activity", "summary"}:
            raise HTTPException(status_code=400, detail="Choose format csv/json and kind activity/summary.")

        def parse_filter_date(value: Optional[str], field: str) -> Optional[datetime.date]:
            if not value:
                return None
            try:
                return datetime.date.fromisoformat(value)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=f"{field} must use YYYY-MM-DD.") from exc

        start = parse_filter_date(start_date, "start_date")
        end = parse_filter_date(end_date, "end_date")
        if start and end and start > end:
            raise HTTPException(status_code=400, detail="start_date must not be after end_date.")
        clean_profile = str(profile or "").strip()
        allowed_users_export = (
            self.get_allowed_users() if self.get_allowed_users is not None else self.config.PLEX_ALLOWED_USERS
        )
        if clean_profile and allowed_users_export:
            canonical_profiles = {name.casefold(): name for name in allowed_users_export}
            if clean_profile.casefold() not in canonical_profiles:
                raise HTTPException(status_code=400, detail="profile must be one of the configured media profiles.")
            clean_profile = canonical_profiles[clean_profile.casefold()]
        clean_media_type = str(media_type or "").strip().lower() or None
        if clean_media_type and clean_media_type not in {"movie", "episode", "show", "tv", "anime"}:
            raise HTTPException(status_code=400, detail="Unsupported media_type filter.")
        clean_viewing = str(viewing or "").strip().lower() or None
        if clean_viewing and clean_viewing not in {"solo", "shared"}:
            raise HTTPException(status_code=400, detail="viewing must be solo or shared.")
        clean_server = str(server or "").strip() or None
        clean_tracker = str(tracker or "").strip().lower() or None
        filter_values = {
            "start_date": start.isoformat() if start else None,
            "end_date": end.isoformat() if end else None,
            "profile": clean_profile or None,
            "media_type": clean_media_type,
            "server": clean_server,
            "tracker": clean_tracker,
            "viewing": clean_viewing,
        }
        local_zone = self.now().astimezone().tzname() or "server local time"
        timestamp_semantics = (
            "Original event timestamp text is preserved. Naiv"
            "e event timestamps use server local time; date f"
            "ilters compare offset-aware timestamps in server"
            " local time while retaining their original offse"
            "t in the export."
        )
        generated_at = self.now(timezone.utc).isoformat()
        if export_kind == "activity":
            rows = self.analytics_mgr.get_activity_export_rows(
                start_date=start,
                end_date=end,
                profile=clean_profile,
                media_type=clean_media_type,
                server=clean_server,
                tracker=clean_tracker,
                viewing=clean_viewing,
            )
            payload: dict[str, Any] = {
                "schema_version": 1,
                "generated_at": generated_at,
                "timezone": local_zone,
                "timestamp_semantics": timestamp_semantics,
                "filters": filter_values,
                "records": rows,
            }
        else:
            summary = self.analytics_mgr.get_summary(
                period="all",
                is_admin=True,
                profile_username=clean_profile,
                start_date=start,
                end_date=end,
                media_type_filter=clean_media_type,
                server_filter=clean_server,
                tracker_filter=clean_tracker,
                viewing_filter=clean_viewing,
            )
            payload = {
                "schema_version": 1,
                "generated_at": generated_at,
                "timezone": local_zone,
                "timestamp_semantics": timestamp_semantics,
                "filters": filter_values,
                "summary": summary,
            }

        filename = f"omniscrobble_{export_kind}_{self.now().strftime('%Y%m%d')}.{export_format}"
        if export_format == "json":
            return Response(
                content=json.dumps(payload, ensure_ascii=False, indent=2),
                media_type="application/json; charset=utf-8",
                headers={"Content-Disposition": f"attachment; filename={filename}"},
            )

        buffer = io.StringIO(newline="")
        if export_kind == "activity":
            fields = [
                "operation_id",
                "timestamp",
                "profile",
                "server",
                "action",
                "title",
                "media_type",
                "progress",
                "delivery_status",
                "tracker_delivery",
                "viewing",
                "player",
            ]
            dict_writer = csv.DictWriter(buffer, fieldnames=fields, extrasaction="ignore", lineterminator="\r\n")
            dict_writer.writeheader()
            for row in payload["records"]:
                safe_row = {}
                for field in fields:
                    raw_value = row.get(field, "")
                    value = (
                        json.dumps(raw_value, ensure_ascii=False, sort_keys=True)
                        if isinstance(raw_value, (dict, list))
                        else str(raw_value)
                    )
                    safe_row[field] = f"'{value}" if value.startswith(("=", "+", "-", "@", "\t", "\r")) else value
                dict_writer.writerow(safe_row)
        else:
            summary_writer = csv.writer(buffer, lineterminator="\r\n")
            summary_writer.writerow(["metric", "value"])
            for name, value in payload["summary"].items():
                serialized = (
                    json.dumps(value, ensure_ascii=False, sort_keys=True)
                    if isinstance(value, (dict, list))
                    else str(value)
                )
                safe_name = f"'{name}" if name.startswith(("=", "+", "-", "@", "\t", "\r")) else name
                safe_value = f"'{serialized}" if serialized.startswith(("=", "+", "-", "@", "\t", "\r")) else serialized
                summary_writer.writerow([safe_name, safe_value])
        return Response(
            content=buffer.getvalue(),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f"attachment; filename={filename}"},
        )


def create_router(handlers: Mapping[str, Callable[..., Any]]) -> APIRouter:
    return create_bound_router(handlers, _ROUTES, "analytics")
