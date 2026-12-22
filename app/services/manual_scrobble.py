"""Manual playback/history workflows using existing delivery and retry services."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from datetime import datetime, timezone, tzinfo
from typing import TYPE_CHECKING, Any, Literal, Optional

from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from app.plex_parser import ParsedMedia
from app.services.media_events import EventLog
from app.services.result_normalizer import RetryDisposition, delivery_outcome
from app.services.tracker_capabilities import capability_skip_reason
from app.services.user_manager import is_valid_named_profile

if TYPE_CHECKING:
    from app.clients.trakt_client import TraktClient
    from app.config import Config
    from app.metrics import MetricsRegistry
    from app.services.match_override_manager import MatchOverrideManager
    from app.services.multi_tracker import MultiTrackerManager
    from app.services.notifier import Notifier
    from app.services.playback_manager import PlaybackManager
    from app.services.queue_manager import QueueManager
    from app.services.user_manager import UserClientManager


def _includes_trakt(trackers: Optional[list[str]]) -> bool:
    return trackers is None or any(tracker.lower() == "trakt" for tracker in trackers)


def _normalize_watched_at(raw: str | None, fallback: datetime) -> str:
    """Parse an optional ISO-8601 or activity timestamp string into a UTC ISO-8601 string."""
    if raw is None or not raw.strip():
        return fallback.astimezone(timezone.utc).isoformat()
    cleaned = raw.strip()
    parsed: datetime | None = None
    try:
        parsed = datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
    except ValueError:
        try:
            parsed = datetime.strptime(cleaned, "%Y-%m-%d %H:%M:%S")
        except ValueError as exc:
            raise ValueError("Invalid watched_at timestamp. Use ISO-8601 or YYYY-MM-DD HH:MM:SS.") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat()


class ManualScrobbleRequest(BaseModel):
    action: Optional[str] = "watched"  # "watched" or "start"
    media_type: Optional[str] = None
    title: Optional[str] = None
    show_title: Optional[str] = None
    year: Optional[int] = None
    show_year: Optional[int] = None
    season: Optional[int] = None
    episode: Optional[int] = None
    ids: dict[str, Any] = {}
    show_ids: dict[str, Any] = {}
    duration_ms: Optional[int] = None
    trackers: Optional[list[str]] = None
    cowatch: Optional[bool] = False
    incognito_override_confirmed: bool = False
    watched_at: Optional[str] = None
    source_event_id: Optional[str] = None
    remember_mapping: bool = False
    match_server_type: Optional[str] = None
    original_title: Optional[str] = None
    original_show_title: Optional[str] = None
    original_year: Optional[int] = None
    original_show_year: Optional[int] = None
    show_rating_key: Optional[str] = None
    media: Optional[dict[str, Any]] = None

    model_config = {"extra": "ignore"}

    def incognito_override_target(self) -> str | None:
        trackers = self.trackers or []
        if (self.action or "watched").strip().lower() != "watched" or self.cowatch or len(trackers) != 1:
            return None
        target = trackers[0].strip().lower()
        if target == "letterboxd":
            return None
        media_type = self.media_type or (self.media or {}).get("media_type") or "movie"
        return target if capability_skip_reason(target, "history", media_type) is None else None


class RemoveHistoryRequest(BaseModel):
    media_type: Optional[str] = None
    title: Optional[str] = None
    show_title: Optional[str] = None
    year: Optional[int] = None
    season: Optional[int] = None
    episode: Optional[int] = None
    ids: dict[str, Any] = {}
    trackers: Optional[list[str]] = None
    cowatch: Optional[bool] = False
    media: Optional[dict[str, Any]] = None

    model_config = {"extra": "ignore"}


@dataclass(kw_only=True)
class ManualScrobbleWorkflow:
    """Submit manual intent after the HTTP boundary has resolved its actor.

    Tracker delivery and queue recovery keep their existing contracts, including
    quarantining uncertain history outcomes instead of retrying automatically.
    """

    config: type[Config]
    trakt: TraktClient
    user_mgr: UserClientManager
    multi_tracker: MultiTrackerManager
    playback_mgr: PlaybackManager
    queue_mgr: QueueManager
    notifier: Notifier
    metrics_registry: MetricsRegistry
    logger: logging.Logger
    now: Callable[[tzinfo | None], datetime]
    create_task: Callable[[Coroutine[Any, Any, Any]], asyncio.Task[Any]]
    log_event: EventLog
    record_watch_stat: Callable[[ParsedMedia], None]
    record_queue_delivery: Callable[[str, str, int, str, str, int], None]
    _aggregate_delivery_status: Callable[[dict[str, str]], str]
    _tracker_delivery_from_result: Callable[[dict[str, Any], str], dict[str, str]]
    update_source_event_delivery: Callable[[str, dict[str, str], Optional[dict[str, Any]]], bool] | None = None
    match_override_mgr: MatchOverrideManager | None = None

    async def scrobble(
        self, payload: ManualScrobbleRequest, admin_user: str, *, audit_override: Callable[[], None] | None = None
    ) -> dict[str, Any]:
        req_action = (payload.action or "watched").lower().strip()
        is_start = req_action == "start"
        m_dict = payload.media or {}
        m_type = payload.media_type or m_dict.get("media_type") or "movie"
        m_title = payload.title or m_dict.get("title") or m_dict.get("show_title") or "Unknown"
        m_show_title = payload.show_title or m_dict.get("show_title")
        m_year = payload.year if payload.year is not None else m_dict.get("year")
        m_show_year = payload.show_year if payload.show_year is not None else m_dict.get("show_year")
        m_season = payload.season if payload.season is not None else m_dict.get("season")
        m_episode = payload.episode if payload.episode is not None else m_dict.get("episode")
        m_ids = payload.ids or m_dict.get("ids") or {}
        m_show_ids = payload.show_ids or m_dict.get("show_ids") or m_dict.get("series_ids") or {}
        m_ids_scope: Literal["auto", "show", "episode"] = (
            "show"
            if (m_type == "episode" and m_show_ids and not m_ids)
            else ("episode" if (m_type == "episode" and m_ids and not m_show_ids) else "auto")
        )
        m_duration_ms = payload.duration_ms if payload.duration_ms is not None else m_dict.get("duration_ms")

        if is_start:
            prog = 1.0
            media_obj = ParsedMedia(
                event="media.play",
                username=admin_user,
                media_type=m_type,
                title=m_title,
                show_title=m_show_title,
                year=m_year,
                show_year=m_show_year,
                season=m_season,
                episode=m_episode,
                duration_ms=m_duration_ms,
                progress=prog,
                ids=m_ids,
                show_ids=m_show_ids,
                ids_scope=m_ids_scope,
                player="Web Dashboard",
            )
            # Register in active streaming sessions widget
            media_obj._explicit_viewing = True
            incognito = self.multi_tracker.eligibility.live_viewing(media_obj)
            if not incognito.eligible:
                return {"status": "skipped", "action": "start", "reason": incognito.reason}
            self.playback_mgr.update_playback(media_obj, state="playing")

            dispatch_res = await self.multi_tracker.dispatch_scrobble(
                action="start",
                media=media_obj,
                trakt_client=self.trakt,
                progress=prog,
                selected_trackers=payload.trackers,
            )

            cowatch_synced = False
            partner_user = self.config.CO_WATCH_USER
            if payload.cowatch and is_valid_named_profile(partner_user) and _includes_trakt(payload.trackers):
                try:
                    cw_client = self.user_mgr.get_client(partner_user)
                    if cw_client.is_authenticated():
                        partner_media = ParsedMedia(
                            event="media.play",
                            username=partner_user,
                            media_type=m_type,
                            title=m_title,
                            show_title=m_show_title,
                            year=m_year,
                            show_year=m_show_year,
                            season=m_season,
                            episode=m_episode,
                            duration_ms=m_duration_ms,
                            progress=prog,
                            ids=m_ids,
                            show_ids=m_show_ids,
                            ids_scope=m_ids_scope,
                            player="Web Dashboard (Co-Watch)",
                        )
                        partner_result = await self.multi_tracker.dispatch_scrobble(
                            action="start",
                            media=partner_media,
                            trakt_client=cw_client,
                            progress=prog,
                            selected_trackers=["trakt"],
                        )
                        cowatch_synced = delivery_outcome(partner_result.get("trakt")).legacy_state == "success"
                        if cowatch_synced:
                            self.metrics_registry.record_cowatch("success")
                except Exception as e:
                    self.logger.error(f"Error starting playback for co-watch partner @{partner_user}: {e}")

            cowatch_status = {"synced": cowatch_synced, "target": partner_user} if cowatch_synced else None
            self.log_event(media_obj, "manual_start", dispatch_res, cowatch_status=cowatch_status)

            synced_list = dispatch_res.get("trackers", ["trakt"])
            self.create_task(
                self.notifier.dispatch(
                    media_obj,
                    "playback_start",
                    cowatch_partner=partner_user if cowatch_synced else None,
                    trackers=synced_list,
                )
            )
            return {"status": "success", "action": "start", "result": dispatch_res, "cowatch_synced": cowatch_synced}

        else:
            watched_at = _normalize_watched_at(payload.watched_at, self.now(timezone.utc))
            media_obj = ParsedMedia(
                event="manual.scrobble",
                username=admin_user,
                media_type=m_type,
                title=m_title,
                show_title=m_show_title,
                year=m_year,
                show_year=m_show_year,
                season=m_season,
                episode=m_episode,
                duration_ms=m_duration_ms,
                progress=100.0,
                ids=m_ids,
                show_ids=m_show_ids,
                ids_scope=m_ids_scope,
                player="Web Dashboard",
            )
            # Clear any active playback session for this item
            media_obj._explicit_viewing = True
            media_obj._manual_history_action = True
            override_target = payload.incognito_override_target()
            incognito = self.multi_tracker.eligibility.live_viewing(media_obj)
            if (
                incognito.code == "manual_override_available"
                and override_target is not None
                and payload.incognito_override_confirmed
                and audit_override is not None
            ):
                media_obj._incognito_override_confirmed = True
                incognito = self.multi_tracker.eligibility.live_viewing(media_obj)
                if incognito.eligible:
                    await run_in_threadpool(audit_override)
            if not incognito.eligible:
                return {
                    "status": "skipped",
                    "action": "watched",
                    "reason": incognito.reason,
                    "override_available": override_target is not None and incognito.code == "manual_override_available",
                }
            saved_override: dict[str, Any] | None = None
            if (
                payload.remember_mapping
                and self.match_override_mgr is not None
                and not media_obj._incognito_override_confirmed
            ):
                if m_type == "episode":
                    lookup_title = (payload.original_show_title or m_show_title or "").strip()
                    # Never fall back from show_year to episode media.year.
                    lookup_year = payload.original_show_year if payload.original_show_year is not None else None
                    override_ids = dict(m_show_ids or {})
                    if lookup_title and (override_ids or m_show_title or m_show_year is not None):
                        try:
                            saved_override = self.match_override_mgr.upsert_override(
                                media_type="episode",
                                match_title=lookup_title,
                                server_type=payload.match_server_type or "any",
                                match_year=lookup_year,
                                show_rating_key=payload.show_rating_key,
                                ids=override_ids,
                                ids_scope="show",
                                override_title=m_show_title,
                                override_show_year=m_show_year,
                            )
                        except ValueError as exc:
                            self.logger.warning("Could not save episode match override: %s", exc)
                else:
                    lookup_title = (payload.original_title or m_title or "").strip()
                    lookup_year = payload.original_year if payload.original_year is not None else m_year
                    override_ids = dict(m_ids or {})
                    if lookup_title and (override_ids or m_title or m_year is not None):
                        try:
                            saved_override = self.match_override_mgr.upsert_override(
                                media_type="movie",
                                match_title=lookup_title,
                                server_type=payload.match_server_type or "any",
                                match_year=lookup_year,
                                show_rating_key=payload.show_rating_key,
                                ids=override_ids,
                                ids_scope="auto",
                                override_title=m_title,
                                override_year=m_year,
                            )
                        except ValueError as exc:
                            self.logger.warning("Could not save movie match override: %s", exc)
            self.playback_mgr.stop_playback(media_obj)

            dispatch_res = await self.multi_tracker.dispatch_manual_scrobble(
                media=media_obj,
                trakt_client=self.trakt,
                selected_trackers=[override_target]
                if media_obj._incognito_override_confirmed and override_target
                else payload.trackers,
                watched_at=watched_at,
            )

            retry_payloads = dispatch_res.pop("retry_payloads", {})
            retryable_trackers = set(dispatch_res.get("retryable_trackers") or [])
            error_codes = dispatch_res.get("tracker_error_codes") or {}
            queued_trackers = list(dispatch_res.get("queued_trackers") or [])
            for tracker in retryable_trackers:
                if error_codes.get(tracker) == 429 and tracker not in queued_trackers:
                    queued_trackers.append(tracker)
            dispatch_res["queued_trackers"] = queued_trackers
            tracker_delivery = self._tracker_delivery_from_result(dispatch_res, "manual_scrobble")
            dispatch_res["status"] = self._aggregate_delivery_status(tracker_delivery)

            cowatch_synced = False
            partner_user = self.config.CO_WATCH_USER
            if payload.cowatch and is_valid_named_profile(partner_user) and _includes_trakt(payload.trackers):
                try:
                    cw_client = self.user_mgr.get_client(partner_user)
                    if cw_client.is_authenticated():
                        partner_media = ParsedMedia(
                            event="manual.scrobble",
                            username=partner_user,
                            media_type=m_type,
                            title=m_title,
                            show_title=m_show_title,
                            year=m_year,
                            show_year=m_show_year,
                            season=m_season,
                            episode=m_episode,
                            duration_ms=m_duration_ms,
                            progress=100.0,
                            ids=m_ids,
                            show_ids=m_show_ids,
                            ids_scope=m_ids_scope,
                        )
                        partner_result = await self.multi_tracker.dispatch_manual_scrobble(
                            media=partner_media,
                            trakt_client=cw_client,
                            selected_trackers=["trakt"],
                            watched_at=watched_at,
                        )
                        cowatch_synced = "trakt" in partner_result.get("synced_trackers", [])
                        if cowatch_synced:
                            self.metrics_registry.record_cowatch("success")
                except Exception as e:
                    self.logger.error(f"Error dual-scrobbling manual watch for co-watch partner @{partner_user}: {e}")

            all_skipped = dispatch_res.get("status") == "skipped" and not cowatch_synced
            if not all_skipped:
                self.record_watch_stat(media_obj)

            cowatch_status = {"synced": cowatch_synced, "target": partner_user} if cowatch_synced else None
            source_event_id = (payload.source_event_id or "").strip()
            source_event_updated = False
            if source_event_id and self.update_source_event_delivery is not None:
                raw_errors = dispatch_res.get("errors")
                errors_map: dict[str, Any] = raw_errors if isinstance(raw_errors, dict) else {}
                raw_skipped = dispatch_res.get("skipped")
                skipped_map: dict[str, Any] = raw_skipped if isinstance(raw_skipped, dict) else {}
                per_tracker_results: dict[str, Any] = {}
                for tracker, state in tracker_delivery.items():
                    if tracker in errors_map:
                        per_tracker_results[tracker] = {"error": errors_map[tracker]}
                    elif tracker in skipped_map:
                        per_tracker_results[tracker] = skipped_map[tracker]
                    elif state in {"success", "queued"}:
                        per_tracker_results[tracker] = {"reason": "Re-sent via Fix Match."}
                source_event_updated = self.update_source_event_delivery(
                    source_event_id, tracker_delivery, per_tracker_results
                )
            if source_event_updated:
                event_id = source_event_id
            else:
                event_id = self.log_event(media_obj, "manual_scrobble", dispatch_res, cowatch_status=cowatch_status)

            for tracker in retryable_trackers:
                if tracker == "trakt":
                    event_type = "sync_history"
                    queue_payload = retry_payloads["trakt"]
                elif tracker == "simkl":
                    event_type = "simkl_sync_history"
                    queue_payload = {"media": media_obj.model_dump(mode="json"), "watched_at": watched_at}
                else:
                    continue

                outcome = delivery_outcome(
                    {"status": "error", "code": error_codes.get(tracker)}, duplicate_sensitive=True
                )
                rate_limited = outcome.retry == RetryDisposition.AUTOMATIC
                reason = str((dispatch_res.get("errors") or {}).get(tracker) or "Temporary tracker failure")
                queue_status = outcome.queue_status
                if not rate_limited:
                    reason = "Outcome uncertain after manual delivery; retry may duplicate watch history."
                queue_item_id = self.queue_mgr.enqueue(
                    event_type,
                    queue_payload,
                    error=reason,
                    event_id=event_id,
                    status=queue_status,
                    eligibility_media=media_obj,
                    source_service="dashboard",
                )
                self.record_queue_delivery(
                    event_id,
                    event_type,
                    queue_item_id,
                    "queued" if rate_limited else "failed",
                    "Rate limited; saved for automatic retry." if rate_limited else reason,
                    1,
                )

            if not media_obj._incognito_override_confirmed and not all_skipped:
                self.create_task(
                    self.notifier.dispatch(
                        media_obj,
                        "mark_watched",
                        cowatch_partner=partner_user if cowatch_synced else None,
                        trackers=dispatch_res.get("synced_trackers", ["trakt"]),
                    )
                )
            response_body: dict[str, Any] = {
                "status": dispatch_res.get("status", "success"),
                "action": "watched",
                "result": dispatch_res,
                "cowatch_synced": cowatch_synced,
                "event_id": event_id,
            }
            if source_event_id:
                response_body["source_event_id"] = source_event_id
                response_body["source_event_updated"] = source_event_updated
            if saved_override is not None:
                response_body["match_override_saved"] = True
                response_body["match_override_id"] = saved_override["id"]
            elif payload.remember_mapping:
                response_body["match_override_saved"] = False
            return response_body

    async def remove_history(self, payload: RemoveHistoryRequest, admin_user: str) -> dict[str, Any]:
        m_dict = payload.media or {}
        m_type = payload.media_type or m_dict.get("media_type") or "movie"
        m_title = payload.title or m_dict.get("title") or m_dict.get("show_title") or "Unknown"
        m_show_title = payload.show_title or m_dict.get("show_title")
        m_year = payload.year if payload.year is not None else m_dict.get("year")
        m_season = payload.season if payload.season is not None else m_dict.get("season")
        m_episode = payload.episode if payload.episode is not None else m_dict.get("episode")
        m_ids = payload.ids or m_dict.get("ids") or {}

        media_obj = ParsedMedia(
            event="manual.unscrobble",
            username=admin_user,
            media_type=m_type,
            title=m_title,
            show_title=m_show_title,
            year=m_year,
            season=m_season,
            episode=m_episode,
            progress=0.0,
            ids=m_ids,
        )

        dispatch_res = await self.multi_tracker.dispatch_unscrobble(
            media=media_obj,
            trakt_client=self.trakt,
            selected_trackers=payload.trackers,
        )

        cowatch_removed = False
        partner_user = self.config.CO_WATCH_USER
        if payload.cowatch and is_valid_named_profile(partner_user) and _includes_trakt(payload.trackers):
            try:
                cw_client = self.user_mgr.get_client(partner_user)
                if cw_client.is_authenticated():
                    partner_media = ParsedMedia(
                        event="manual.unscrobble",
                        username=partner_user,
                        media_type=m_type,
                        title=m_title,
                        show_title=m_show_title,
                        year=m_year,
                        season=m_season,
                        episode=m_episode,
                        progress=0.0,
                        ids=m_ids,
                    )
                    partner_result = await self.multi_tracker.dispatch_unscrobble(
                        media=partner_media,
                        trakt_client=cw_client,
                        selected_trackers=["trakt"],
                    )
                    cowatch_removed = "trakt" in partner_result.get("removed_trackers", [])
            except Exception as e:
                self.logger.error(f"Error removing history for co-watch partner @{partner_user}: {e}")

        cowatch_status = {"synced": cowatch_removed, "target": partner_user} if cowatch_removed else None
        self.log_event(media_obj, "unscrobble", dispatch_res, cowatch_status=cowatch_status)

        return {"status": "success", "result": dispatch_res, "cowatch_removed": cowatch_removed}
