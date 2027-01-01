"""Manual playback/history workflows using existing delivery and retry services."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from datetime import datetime, timezone, tzinfo
from math import ceil
from typing import TYPE_CHECKING, Any, Literal, Mapping, Optional

from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from app.plex_parser import ParsedMedia
from app.services.manual_runtime import ManualRuntimeResolver, normalize_explicit_duration
from app.services.media_events import EventLog
from app.services.result_normalizer import RetryDisposition, delivery_outcome
from app.services.tracker_capabilities import capability_skip_reason
from app.services.user_manager import is_valid_named_profile

if TYPE_CHECKING:
    from app.clients.trakt_client import TraktClient
    from app.config import Config
    from app.metrics import MetricsRegistry
    from app.services.completion_policy import CompletionPolicy
    from app.services.eligibility import EligibilityDecision
    from app.services.match_override_manager import MatchOverrideManager
    from app.services.multi_tracker import MultiTrackerManager
    from app.services.notifier import Notifier
    from app.services.playback_manager import PlaybackManager
    from app.services.queue_manager import QueueManager
    from app.services.settings_manager import SettingsManager
    from app.services.user_manager import UserClientManager


def _skip_reason_code(decision: EligibilityDecision) -> str:
    if decision.code == "media_filtered":
        if "duration below minimum" in (decision.reason or "").lower():
            return "below_min_duration"
        return "media_filtered"
    if decision.code in {"viewing_excluded", "viewing_unverified", "manual_override_available"}:
        return "blocked_privacy"
    return decision.code or "skipped"


def _includes_trakt(trackers: Optional[list[str]]) -> bool:
    return trackers is None or any(tracker.lower() == "trakt" for tracker in trackers)


def _includes_simkl(trackers: Optional[list[str]]) -> bool:
    return trackers is None or any(tracker.lower() == "simkl" for tracker in trackers)


def _merge_non_conflicting_ids(existing: Mapping[str, Any], incoming: Mapping[str, Any]) -> dict[str, Any]:
    merged = dict(existing)
    for key, val in incoming.items():
        if key not in merged or merged[key] in (None, ""):
            merged[key] = val
    return merged


def _manual_status_to_response(manual_status: str) -> str:
    if manual_status == "delivered":
        return "success"
    if manual_status == "completed_pending_delivery":
        return "queued"
    if manual_status == "partial":
        return "partial"
    if manual_status in {"skipped", "cancelled"}:
        return "skipped"
    return "failed"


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


def _epoch_to_iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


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
    duration_minutes: Optional[float] = None
    manual_mode: Optional[Literal["timed", "start_only"]] = None
    runtime_source: Optional[str] = None
    manual_session_key: Optional[str] = None
    manual_generation: Optional[str] = None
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


class ManualSessionControlRequest(BaseModel):
    session_key: str
    generation: Optional[str] = None
    clear_provider: bool = True

    model_config = {"extra": "ignore"}


class ManualSessionFinishRequest(BaseModel):
    session_key: str
    generation: Optional[str] = None
    watched_at: Optional[str] = None
    trackers: Optional[list[str]] = None
    cowatch: Optional[bool] = None
    confirm_stale: bool = False

    model_config = {"extra": "ignore"}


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
    runtime_resolver: ManualRuntimeResolver | None = None
    completion_policy: CompletionPolicy | None = None
    settings_mgr: SettingsManager | None = None
    clock: Callable[[], float] | None = None

    def _now_epoch(self) -> float:
        return self.clock() if self.clock is not None else self.now(timezone.utc).timestamp()

    def _effective_threshold(self, media_type: str) -> float:
        policy = self.completion_policy or getattr(self.multi_tracker, "completion_policy", None)
        if policy is not None:
            return float(policy.decide(media_type, 0.0).required_threshold)
        if hasattr(self.config, "get_threshold"):
            return float(self.config.get_threshold(media_type))
        return 90.0 if media_type == "movie" else 80.0

    def _min_duration_seconds(self) -> int:
        if self.settings_mgr is not None and hasattr(self.settings_mgr, "get_rules_settings"):
            raw = self.settings_mgr.get_rules_settings().get("min_duration_seconds", 0)
            return max(0, int(raw)) if isinstance(raw, (int, float)) and not isinstance(raw, bool) else 0
        raw_cfg = getattr(self.config, "MIN_DURATION_SECONDS", 0)
        return max(0, int(raw_cfg)) if isinstance(raw_cfg, (int, float)) and not isinstance(raw_cfg, bool) else 0

    def _build_start_outcomes(
        self,
        dispatch_res: dict[str, Any],
        selected_trackers: list[str] | None,
        cowatch_outcome: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        outcomes: dict[str, Any] = {}
        raw_skipped = dispatch_res.get("skipped")
        skipped_map: dict[str, Any] = raw_skipped if isinstance(raw_skipped, dict) else {}
        candidates = (
            [("mal" if t.lower() == "myanimelist" else t.lower()) for t in selected_trackers]
            if selected_trackers is not None
            else ["trakt", "simkl"]
        )
        for tracker in candidates:
            if tracker in skipped_map:
                reason = skipped_map[tracker]
                outcomes[tracker] = {
                    "status": "skipped",
                    "reason": str(reason.get("reason") if isinstance(reason, dict) else reason or "skipped"),
                }
                continue
            raw_res = dispatch_res.get("myanimelist" if tracker == "mal" else tracker)
            if raw_res is None:
                continue
            legacy_state = delivery_outcome(raw_res).legacy_state
            outcomes[tracker] = {
                "status": "started" if legacy_state == "success" else legacy_state,
            }
        for tracker, reason in skipped_map.items():
            key = "mal" if tracker == "myanimelist" else tracker
            if key not in outcomes:
                outcomes[key] = {
                    "status": "skipped",
                    "reason": str(reason.get("reason") if isinstance(reason, dict) else reason or "skipped"),
                }
        if cowatch_outcome is not None:
            outcomes["cowatch"] = cowatch_outcome
        return outcomes

    def _session_progress_percent(self, session: dict[str, Any]) -> float:
        manual = session.get("manual_playback")
        if not isinstance(manual, dict):
            return 1.0
        runtime_raw = manual.get("runtime_ms")
        if not isinstance(runtime_raw, (int, float)) or isinstance(runtime_raw, bool) or runtime_raw <= 0:
            return float(session.get("progress") or 1.0)
        elapsed_ms = self.playback_mgr.manual_elapsed_ms(session, self._now_epoch())
        return min(100.0, max(0.0, (elapsed_ms / float(runtime_raw)) * 100.0))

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
        m_ids = dict(payload.ids or m_dict.get("ids") or {})
        m_show_ids = dict(payload.show_ids or m_dict.get("show_ids") or m_dict.get("series_ids") or {})
        m_ids_scope: Literal["auto", "show", "episode"] = (
            "show"
            if (m_type == "episode" and m_show_ids and not m_ids)
            else ("episode" if (m_type == "episode" and m_ids and not m_show_ids) else "auto")
        )
        m_duration_ms = payload.duration_ms if payload.duration_ms is not None else m_dict.get("duration_ms")

        if is_start:
            prog = 1.0
            requested_mode: Literal["timed", "start_only"] = payload.manual_mode or "start_only"
            explicit_ms, explicit_source = normalize_explicit_duration(
                m_duration_ms,
                payload.duration_minutes,
                requested_source=payload.runtime_source,
            )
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
                duration_ms=explicit_ms,
                progress=prog,
                ids=m_ids,
                show_ids=m_show_ids,
                ids_scope=m_ids_scope,
                player="Web Dashboard",
                server_type="dashboard",
            )
            media_obj._explicit_viewing = True

            # Check Incognito before catalog detail enrichment or creating session state.
            initial_decision = self.multi_tracker.eligibility.live_viewing(media_obj)
            if not initial_decision.eligible:
                return {
                    "status": "skipped",
                    "action": "start",
                    "manual_mode": requested_mode,
                    "reason_code": _skip_reason_code(initial_decision),
                    "reason": initial_decision.reason,
                }

            resolved_ms = explicit_ms
            resolved_source = explicit_source
            if requested_mode == "timed" and resolved_ms is None:
                if self.runtime_resolver is None:
                    return {
                        "status": "runtime_required",
                        "action": "start",
                        "manual_mode": "timed",
                        "reason_code": "runtime_unavailable",
                        "reason": (
                            "Verified runtime is required for timed auto-completion. "
                            "Enter a duration in minutes, use Start-Only, or Mark Watched."
                        ),
                    }
                resolution = await self.runtime_resolver.resolve(media_obj)
                if resolution.duration_ms is None:
                    return {
                        "status": "runtime_required",
                        "action": "start",
                        "manual_mode": "timed",
                        "reason_code": resolution.reason_code,
                        "reason": (
                            "Verified runtime is required for timed auto-completion. "
                            "Enter a duration in minutes, use Start-Only, or Mark Watched."
                        ),
                    }
                resolved_ms = resolution.duration_ms
                resolved_source = resolution.source
                if m_type == "episode":
                    if resolution.enriched_show_ids:
                        m_show_ids = _merge_non_conflicting_ids(m_show_ids, resolution.enriched_show_ids)
                    if resolution.enriched_ids:
                        m_ids = _merge_non_conflicting_ids(m_ids, resolution.enriched_ids)
                    if m_ids:
                        m_ids_scope = "episode"
                    elif m_show_ids:
                        m_ids_scope = "show"
                    media_obj = media_obj.model_copy(
                        update={
                            "duration_ms": resolved_ms,
                            "ids": m_ids,
                            "show_ids": m_show_ids,
                            "ids_scope": m_ids_scope,
                        }
                    )
                elif resolution.enriched_ids:
                    m_ids = _merge_non_conflicting_ids(m_ids, resolution.enriched_ids)
                    media_obj = media_obj.model_copy(update={"duration_ms": resolved_ms, "ids": m_ids})
                else:
                    media_obj = media_obj.model_copy(update={"duration_ms": resolved_ms})
                media_obj._explicit_viewing = True

            if requested_mode == "timed":
                post_enrichment_decision = self.multi_tracker.eligibility.live_viewing(media_obj)
                if not post_enrichment_decision.eligible:
                    return {
                        "status": "skipped",
                        "action": "start",
                        "manual_mode": "timed",
                        "reason_code": _skip_reason_code(post_enrichment_decision),
                        "reason": post_enrichment_decision.reason,
                    }

            threshold_pct = self._effective_threshold(m_type)
            min_dur_sec = self._min_duration_seconds()
            partner_user = self.config.CO_WATCH_USER
            cowatch_partner = partner_user if (payload.cowatch and is_valid_named_profile(partner_user)) else None
            session = self.playback_mgr.start_manual_session(
                media_obj,
                mode=requested_mode,
                runtime_ms=resolved_ms,
                runtime_source=resolved_source or "unavailable",
                threshold_percent=threshold_pct,
                min_duration_seconds=min_dur_sec,
                selected_trackers=payload.trackers,
                cowatch_intended=bool(payload.cowatch),
                cowatch_partner=cowatch_partner,
            )
            session_media = session["parsed_media"]
            media_obj = media_obj.model_copy(update={"raw_payload": dict(session_media.raw_payload)})
            media_obj._explicit_viewing = True

            dispatch_res = await self.multi_tracker.dispatch_scrobble(
                action="start",
                media=media_obj,
                trakt_client=self.trakt,
                progress=prog,
                selected_trackers=payload.trackers,
            )

            cowatch_synced = False
            cowatch_outcome: dict[str, Any] | None = None
            if payload.cowatch and is_valid_named_profile(partner_user) and _includes_trakt(payload.trackers):
                try:
                    cw_client = self.user_mgr.get_client(partner_user)
                    if cw_client is not self.trakt and cw_client.is_authenticated():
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
                            duration_ms=resolved_ms,
                            progress=prog,
                            ids=m_ids,
                            show_ids=m_show_ids,
                            ids_scope=m_ids_scope,
                            player="Web Dashboard (Co-Watch)",
                            server_type="dashboard",
                        )
                        partner_result = await self.multi_tracker.dispatch_scrobble(
                            action="start",
                            media=partner_media,
                            trakt_client=cw_client,
                            progress=prog,
                            selected_trackers=["trakt"],
                        )
                        cowatch_synced = delivery_outcome(partner_result.get("trakt")).legacy_state == "success"
                        cowatch_outcome = {"status": "started" if cowatch_synced else "failed"}
                        if cowatch_synced:
                            self.metrics_registry.record_cowatch("success")
                    else:
                        cowatch_outcome = {"status": "skipped", "reason": "partner_disconnected"}
                except Exception as e:
                    cowatch_outcome = {"status": "failed", "reason": str(e)[:120]}
                    self.logger.error(f"Error starting playback for co-watch partner @{partner_user}: {e}")

            cowatch_status = {"synced": cowatch_synced, "target": partner_user} if cowatch_synced else None
            event_id = self.log_event(media_obj, "manual_start", dispatch_res, cowatch_status=cowatch_status)
            start_outcomes = self._build_start_outcomes(dispatch_res, payload.trackers, cowatch_outcome)
            self.playback_mgr.update_manual_start_outcomes(
                session["key"],
                session["_generation"],
                start_outcomes,
                activity_event_id=event_id,
            )

            synced_list = dispatch_res.get("trackers", ["trakt"])
            self.create_task(
                self.notifier.dispatch(
                    media_obj,
                    "playback_start",
                    cowatch_partner=partner_user if cowatch_synced else None,
                    trackers=synced_list,
                )
            )
            manual_meta = session["manual_playback"]
            return {
                "status": "success",
                "action": "start",
                "result": dispatch_res,
                "cowatch_synced": cowatch_synced,
                "session_key": session["key"],
                "generation": session["_generation"],
                "manual_mode": manual_meta["mode"],
                "manual_status": manual_meta["status"],
                "runtime_ms": manual_meta["runtime_ms"],
                "runtime_source": manual_meta["runtime_source"],
                "due_at_utc": manual_meta["due_at_utc"],
            }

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
                server_type="dashboard",
            )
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

            # Converge explicit Mark Watched with any matching active manual generation.
            if payload.manual_generation:
                recorded = self.playback_mgr.get_manual_generation_outcome(payload.manual_generation)
                if recorded is not None and recorded.get("status") != "superseded_by_native":
                    rec_status = str(recorded.get("status") or "delivered")
                    return {
                        "status": _manual_status_to_response(rec_status),
                        "action": "watched",
                        "converged": True,
                        "manual_status": rec_status,
                        "reason_code": recorded.get("reason_code"),
                        "destination_outcomes": recorded.get("destination_outcomes", {}),
                        "watched_at": recorded.get("watched_at"),
                    }

            if not payload.source_event_id and not media_obj._incognito_override_confirmed:
                matching = self.playback_mgr.find_matching_manual_session(
                    media_obj,
                    session_key=payload.manual_session_key,
                    generation=payload.manual_generation,
                )
                if matching is not None:
                    completion_res = await self._execute_manual_completion(
                        matching,
                        reason_code="marked_watched_by_user",
                        explicit_watched_at=watched_at,
                        override_trackers=payload.trackers,
                        override_cowatch=payload.cowatch,
                        allow_stale=True,
                        action_label="watched",
                    )
                    if saved_override is not None:
                        completion_res["match_override_saved"] = True
                        completion_res["match_override_id"] = saved_override["id"]
                    elif payload.remember_mapping:
                        completion_res["match_override_saved"] = False
                    return completion_res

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
                    if cw_client is not self.trakt and cw_client.is_authenticated():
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
                            server_type="dashboard",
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
            resolved_queue_items = 0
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
            if source_event_id:
                succeeded_trackers = {t for t, s in tracker_delivery.items() if s == "success"}
                hh_users = {partner_user} if cowatch_synced and partner_user else set()
                resolved_queue_items = self.queue_mgr.resolve_repaired_event_items(
                    source_event_id,
                    trackers=succeeded_trackers,
                    include_household=bool(cowatch_synced),
                    household_usernames=hh_users,
                    household_trackers={"trakt"},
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
            if resolved_queue_items > 0:
                response_body["resolved_queue_items"] = resolved_queue_items
            if saved_override is not None:
                response_body["match_override_saved"] = True
                response_body["match_override_id"] = saved_override["id"]
            elif payload.remember_mapping:
                response_body["match_override_saved"] = False
            return response_body

    async def pause_session(self, payload: ManualSessionControlRequest, admin_user: str) -> dict[str, Any]:
        _ = admin_user
        session, state = self.playback_mgr.pause_manual_session(payload.session_key, payload.generation)
        if state == "uncertain_completion":
            return {
                "status": "confirmation_required",
                "manual_status": "uncertain",
                "reason_code": "completion_interrupted_restart",
                "message": (
                    "Previous completion was interrupted by a restart; "
                    "check tracker history before confirming Finish Now or Cancel to dismiss."
                ),
                "session_key": payload.session_key,
                "generation": payload.generation,
            }
        if state in {"not_found", "not_manual", "generation_conflict", "completion_in_flight", "not_timed"}:
            return {"status": state, "session_key": payload.session_key, "generation": payload.generation}
        if state == "already_completed":
            return {"status": "already_completed", "session_key": payload.session_key, "generation": payload.generation}
        assert session is not None
        manual = session["manual_playback"]
        media = session.get("parsed_media")
        pct = self._session_progress_percent(session)
        if (
            state == "paused"
            and payload.clear_provider
            and isinstance(media, ParsedMedia)
            and self.multi_tracker.eligibility.live_viewing(media).eligible
        ):
            selected = manual.get("selected_trackers")
            wire_prog = max(1.0, min(99.0, round(pct, 1)))
            if _includes_trakt(selected) and self.trakt.is_authenticated():
                if self.multi_tracker.eligibility.execution(media, "trakt", "realtime_playback").eligible:
                    try:
                        await self.trakt.scrobble_pause(media.to_trakt_scrobble_payload(), progress=wire_prog)
                    except Exception as exc:
                        self.logger.debug("Manual pause Trakt update failed: %s", exc)
            simkl_client = getattr(self.multi_tracker, "simkl_client", None)
            if simkl_client is not None and _includes_simkl(selected) and simkl_client.is_authenticated():
                if self.multi_tracker.eligibility.execution(media, "simkl", "realtime_playback").eligible:
                    try:
                        await simkl_client.scrobble_pause(media, progress=wire_prog)
                    except Exception as exc:
                        self.logger.debug("Manual pause Simkl update failed: %s", exc)
        runtime_ms = manual.get("runtime_ms")
        elapsed_ms = int(manual.get("active_elapsed_ms") or 0)
        return {
            "status": state,
            "session_key": session["key"],
            "generation": session["_generation"],
            "manual_status": manual.get("status"),
            "elapsed_ms": elapsed_ms,
            "remaining_ms": max(0, int(runtime_ms) - elapsed_ms) if isinstance(runtime_ms, (int, float)) else None,
        }

    async def resume_session(self, payload: ManualSessionControlRequest, admin_user: str) -> dict[str, Any]:
        _ = admin_user
        existing = self.playback_mgr.sessions.get(payload.session_key)
        if existing is None:
            if payload.generation and self.playback_mgr.get_manual_generation_outcome(payload.generation):
                return {
                    "status": "already_completed",
                    "session_key": payload.session_key,
                    "generation": payload.generation,
                }
            return {"status": "not_found", "session_key": payload.session_key, "generation": payload.generation}
        manual_existing = existing.get("manual_playback")
        if not isinstance(manual_existing, dict):
            return {"status": "not_manual", "session_key": payload.session_key, "generation": payload.generation}
        if payload.generation and existing.get("_generation") != payload.generation:
            return {
                "status": "generation_conflict",
                "session_key": payload.session_key,
                "generation": payload.generation,
            }
        media = existing.get("parsed_media")
        if manual_existing.get("completion_interrupted") and not (
            isinstance(media, ParsedMedia) and self.playback_mgr.is_completion_in_flight(media)
        ):
            return {
                "status": "confirmation_required",
                "manual_status": "uncertain",
                "reason_code": "completion_interrupted_restart",
                "message": (
                    "Previous completion was interrupted by a restart; "
                    "check tracker history before confirming Finish Now or Cancel to dismiss."
                ),
                "session_key": payload.session_key,
                "generation": existing["_generation"],
            }
        if manual_existing.get("mode") != "timed":
            return {"status": "not_timed", "session_key": payload.session_key, "generation": existing["_generation"]}
        if manual_existing.get("completion_claimed"):
            return {
                "status": "completion_in_flight",
                "session_key": payload.session_key,
                "generation": existing["_generation"],
            }
        if isinstance(media, ParsedMedia):
            if manual_existing.get(
                "status"
            ) == "superseded_by_native" and self.playback_mgr.has_overlapping_native_playback(media):
                return {
                    "status": "superseded_by_native",
                    "manual_status": "superseded_by_native",
                    "reason_code": "native_playback_overlap_held",
                    "session_key": payload.session_key,
                    "generation": existing["_generation"],
                }
            started_ts = float(manual_existing.get("started_at_utc") or self._now_epoch())
            live_decision = self.multi_tracker.eligibility.live_viewing(media)
            saved_decision = self.multi_tracker.eligibility.saved_viewing(
                media, occurred_at=_epoch_to_iso(started_ts), persist=False
            )
            if not live_decision.eligible or not saved_decision.eligible:
                return {
                    "status": "blocked_privacy",
                    "manual_status": manual_existing.get("status"),
                    "reason_code": "incognito_blocked",
                    "reason": live_decision.reason if not live_decision.eligible else saved_decision.reason,
                    "session_key": payload.session_key,
                    "generation": existing["_generation"],
                }

        session, state = self.playback_mgr.resume_manual_session(payload.session_key, payload.generation)
        if state == "uncertain_completion":
            return {
                "status": "confirmation_required",
                "manual_status": "uncertain",
                "reason_code": "completion_interrupted_restart",
                "message": (
                    "Previous completion was interrupted by a restart; "
                    "check tracker history before confirming Finish Now or Cancel to dismiss."
                ),
                "session_key": payload.session_key,
                "generation": payload.generation,
            }
        if session is None:
            return {"status": state, "session_key": payload.session_key, "generation": payload.generation}
        manual = session["manual_playback"]
        if (
            state == "resumed"
            and payload.clear_provider
            and isinstance(media, ParsedMedia)
            and _includes_trakt(manual.get("selected_trackers"))
            and self.trakt.is_authenticated()
            and self.multi_tracker.eligibility.execution(media, "trakt", "realtime_playback").eligible
        ):
            pct = self._session_progress_percent(session)
            wire_prog = max(1.0, min(99.0, round(pct, 1)))
            start_payload = media.to_trakt_scrobble_payload()
            start_payload["progress"] = wire_prog
            try:
                await self.trakt.scrobble_start(start_payload)
            except Exception as exc:
                self.logger.debug("Manual resume Trakt refresh failed: %s", exc)
        return {
            "status": state,
            "session_key": session["key"],
            "generation": session["_generation"],
            "manual_status": manual.get("status"),
            "due_at_utc": manual.get("due_at_utc"),
        }

    async def cancel_session(self, payload: ManualSessionControlRequest, admin_user: str) -> dict[str, Any]:
        _ = admin_user
        existing = self.playback_mgr.sessions.get(payload.session_key)
        elapsed_pct = self._session_progress_percent(existing) if existing is not None else 1.0
        session, state = self.playback_mgr.cancel_manual_session(payload.session_key, payload.generation)
        if state == "completion_in_flight":
            return {
                "status": "completion_in_flight",
                "manual_status": "completing",
                "reason_code": "completion_in_flight",
                "message": "Completion is already in flight and cannot be cancelled; check Activity for final status.",
                "session_key": payload.session_key,
                "generation": payload.generation,
            }
        if state == "dismissed_uncertain":
            assert session is not None
            return {
                "status": "cancelled",
                "manual_status": "uncertain",
                "reason_code": "interrupted_completion_dismissed",
                "message": "Cleared interrupted manual session without sending another history write.",
                "session_key": session["key"],
                "generation": session["_generation"],
            }
        if state in {"not_found", "not_manual", "generation_conflict"}:
            return {"status": state, "session_key": payload.session_key, "generation": payload.generation}
        if state in {"already_cancelled", "already_completed"}:
            return {
                "status": state,
                "manual_status": "cancelled" if state == "already_cancelled" else "completed",
                "session_key": payload.session_key,
                "generation": payload.generation,
            }
        assert session is not None
        manual = session["manual_playback"]
        media = session.get("parsed_media")
        if (
            payload.clear_provider
            and isinstance(media, ParsedMedia)
            and self.multi_tracker.eligibility.live_viewing(media).eligible
        ):
            selected = manual.get("selected_trackers")
            if _includes_trakt(selected) and self.trakt.is_authenticated():
                if self.multi_tracker.eligibility.execution(media, "trakt", "realtime_playback").eligible:
                    try:
                        # Trakt /scrobble/stop auto-marks watched at >= 80%; pause instead to prevent accidental watch.
                        if elapsed_pct < 80.0:
                            safe_stop = max(1.0, min(79.0, round(elapsed_pct, 1)))
                            await self.trakt.scrobble_stop(media.to_trakt_scrobble_payload(), progress=safe_stop)
                        else:
                            safe_pause = min(99.0, round(elapsed_pct, 1))
                            await self.trakt.scrobble_pause(media.to_trakt_scrobble_payload(), progress=safe_pause)
                    except Exception as exc:
                        self.logger.debug("Manual cancel Trakt clear failed: %s", exc)
            simkl_client = getattr(self.multi_tracker, "simkl_client", None)
            if simkl_client is not None and _includes_simkl(selected) and simkl_client.is_authenticated():
                if self.multi_tracker.eligibility.execution(media, "simkl", "realtime_playback").eligible:
                    try:
                        safe_simkl = max(1.0, min(79.0, round(elapsed_pct, 1)))
                        await simkl_client.scrobble_stop(media, progress=safe_simkl, min_progress=100)
                    except Exception as exc:
                        self.logger.debug("Manual cancel Simkl clear failed: %s", exc)
        return {
            "status": "cancelled",
            "manual_status": "cancelled",
            "session_key": session["key"],
            "generation": session["_generation"],
        }

    async def finish_session(self, payload: ManualSessionFinishRequest, admin_user: str) -> dict[str, Any]:
        _ = admin_user
        session = self.playback_mgr.sessions.get(payload.session_key)
        if session is None:
            if payload.generation:
                recorded = self.playback_mgr.get_manual_generation_outcome(payload.generation)
                if recorded is not None and recorded.get("status") != "superseded_by_native":
                    rec_status = str(recorded.get("status") or "delivered")
                    return {
                        "status": _manual_status_to_response(rec_status),
                        "converged": True,
                        "manual_status": rec_status,
                        "reason_code": recorded.get("reason_code"),
                        "destination_outcomes": recorded.get("destination_outcomes", {}),
                        "watched_at": recorded.get("watched_at"),
                    }
            return {"status": "not_found", "session_key": payload.session_key, "generation": payload.generation}
        manual = session.get("manual_playback")
        if not isinstance(manual, dict):
            return {"status": "not_manual", "session_key": payload.session_key, "generation": payload.generation}
        if payload.generation and session.get("_generation") != payload.generation:
            return {
                "status": "generation_conflict",
                "session_key": payload.session_key,
                "generation": payload.generation,
            }
        if manual.get("status") in {"confirmation_required", "legacy_stuck", "uncertain"} and not payload.confirm_stale:
            message = (
                "Previous completion was interrupted by a restart. Check tracker history first — confirming Finish Now "
                "may create a duplicate watch entry."
                if manual.get("status") == "uncertain"
                else "Explicit confirmation is required to finish this stale or legacy session."
            )
            return {
                "status": "confirmation_required",
                "manual_status": manual.get("status"),
                "reason_code": manual.get("reason_code"),
                "session_key": session["key"],
                "generation": session["_generation"],
                "message": message,
            }
        media = session.get("parsed_media")
        if isinstance(media, ParsedMedia):
            started_ts = float(manual.get("started_at_utc") or self._now_epoch())
            live_decision = self.multi_tracker.eligibility.live_viewing(media)
            saved_decision = self.multi_tracker.eligibility.saved_viewing(
                media, occurred_at=_epoch_to_iso(started_ts), persist=False
            )
            if not live_decision.eligible or not saved_decision.eligible:
                return {
                    "status": "skipped",
                    "manual_status": manual.get("status"),
                    "reason_code": "incognito_blocked",
                    "reason": live_decision.reason if not live_decision.eligible else saved_decision.reason,
                    "session_key": session["key"],
                    "generation": session["_generation"],
                }
        watched_at_iso = (
            _normalize_watched_at(payload.watched_at, self.now(timezone.utc)) if payload.watched_at else None
        )
        return await self._execute_manual_completion(
            session,
            reason_code="finished_by_user",
            explicit_watched_at=watched_at_iso,
            override_trackers=payload.trackers,
            override_cowatch=payload.cowatch,
            allow_stale=payload.confirm_stale,
            allow_interrupted_retry=bool(payload.confirm_stale),
            action_label="finish",
        )

    async def process_due_sessions(self) -> list[dict[str, Any]]:
        """Process active timed manual sessions that have reached their completion threshold."""
        if self.queue_mgr.restore_blocks_claims:
            return []
        for session in list(self.playback_mgr.sessions.values()):
            manual = session.get("manual_playback")
            media = session.get("parsed_media")
            if not isinstance(manual, dict) or not isinstance(media, ParsedMedia):
                continue
            if manual.get("mode") != "timed" or manual.get("completion_claimed"):
                continue
            current_threshold = self._effective_threshold(media.media_type)
            if float(manual.get("threshold_percent") or 90.0) != current_threshold:
                self.playback_mgr.update_manual_threshold(session["key"], session["_generation"], current_threshold)

        results: list[dict[str, Any]] = []
        due_candidates = [
            (str(s["key"]), str(s["_generation"]))
            for s in self.playback_mgr.get_due_manual_sessions(now=self._now_epoch())
        ]
        for key, gen in due_candidates:
            if self.queue_mgr.restore_blocks_claims:
                break
            current_session = self.playback_mgr.sessions.get(key)
            if current_session is None or str(current_session.get("_generation") or "") != gen:
                continue
            media = current_session.get("parsed_media")
            manual = current_session.get("manual_playback")
            if not isinstance(media, ParsedMedia) or not isinstance(manual, dict):
                continue
            if (
                manual.get("mode") != "timed"
                or manual.get("auto_complete") is not True
                or manual.get("completion_claimed")
                or current_session.get("state") != "playing"
                or manual.get("status") not in {"playing", "completion_due"}
            ):
                continue
            now_ts = self._now_epoch()
            current_threshold = self._effective_threshold(media.media_type)
            if float(manual.get("threshold_percent") or 90.0) != current_threshold:
                self.playback_mgr.update_manual_threshold(key, gen, current_threshold)
            runtime_raw = manual.get("runtime_ms")
            if not isinstance(runtime_raw, (int, float)) or isinstance(runtime_raw, bool) or runtime_raw <= 0:
                continue
            required_ms = ceil(float(runtime_raw) * (current_threshold / 100.0))
            if self.playback_mgr.manual_elapsed_ms(current_session, now_ts) < required_ms:
                continue

            if self.playback_mgr.has_overlapping_native_playback(media):
                self.playback_mgr.mark_manual_superseded(key, gen, now=now_ts)
                results.append(
                    {
                        "status": "superseded_by_native",
                        "manual_status": "superseded_by_native",
                        "session_key": key,
                        "generation": gen,
                    }
                )
                continue

            media_decision = self.multi_tracker.eligibility.media(media)
            if not media_decision.eligible:
                skip_code = _skip_reason_code(media_decision)
                claimed, claim_state = self.playback_mgr.claim_manual_completion(
                    key,
                    gen,
                    reason_code=skip_code,
                    watched_at_utc=now_ts,
                    automatic=True,
                    required_threshold_percent=current_threshold,
                )
                if claimed is not None and claim_state == "claimed":
                    self.playback_mgr.complete_manual_session(
                        key,
                        gen,
                        status="skipped",
                        reason_code=skip_code,
                        destination_outcomes={},
                    )
                    results.append({"status": "skipped", "reason_code": skip_code, "session_key": key})
                continue

            started_ts = float(manual.get("started_at_utc") or now_ts)
            live_decision = self.multi_tracker.eligibility.live_viewing(media)
            saved_decision = self.multi_tracker.eligibility.saved_viewing(
                media, occurred_at=_epoch_to_iso(started_ts), persist=False
            )
            if not live_decision.eligible or not saved_decision.eligible:
                claimed, claim_state = self.playback_mgr.claim_manual_completion(
                    key,
                    gen,
                    reason_code="incognito_blocked",
                    watched_at_utc=now_ts,
                    automatic=True,
                    required_threshold_percent=current_threshold,
                )
                if claimed is not None and claim_state == "claimed":
                    self.playback_mgr.complete_manual_session(
                        key,
                        gen,
                        status="blocked_privacy",
                        reason_code="incognito_blocked",
                        destination_outcomes={},
                        finished_entry=None,
                    )
                    results.append(
                        {"status": "blocked_privacy", "reason_code": "incognito_blocked", "session_key": key}
                    )
                continue

            due_at_raw = manual.get("due_at_utc")
            watched_at_ts = (
                min(now_ts, float(due_at_raw))
                if isinstance(due_at_raw, (int, float)) and not isinstance(due_at_raw, bool)
                else now_ts
            )
            reason_code = "restart_catchup_bounded" if manual.get("restored_catchup") else "threshold_reached"
            outcome = await self._execute_manual_completion(
                current_session,
                reason_code=reason_code,
                watched_at_ts=watched_at_ts,
                allow_stale=False,
                automatic=True,
                required_threshold_percent=current_threshold,
                action_label="timed_completion",
            )
            if outcome.get("status") != "not_due":
                results.append(outcome)
        return results

    async def _execute_manual_completion(
        self,
        session: dict[str, Any],
        *,
        reason_code: str,
        watched_at_ts: float | None = None,
        explicit_watched_at: str | None = None,
        override_trackers: list[str] | None = None,
        override_cowatch: bool | None = None,
        allow_stale: bool = False,
        automatic: bool = False,
        required_threshold_percent: float | None = None,
        allow_interrupted_retry: bool = False,
        action_label: str = "watched",
    ) -> dict[str, Any]:
        session_key = str(session["key"])
        generation = str(session["_generation"])
        manual = session["manual_playback"]
        base_media = session["parsed_media"]
        assert isinstance(base_media, ParsedMedia)

        now_ts = self._now_epoch()
        effective_watched_ts = watched_at_ts if watched_at_ts is not None else now_ts
        watched_at_iso = explicit_watched_at or _epoch_to_iso(effective_watched_ts)

        claimed, claim_state = self.playback_mgr.claim_manual_completion(
            session_key,
            generation,
            reason_code=reason_code,
            watched_at_utc=effective_watched_ts,
            allow_stale=allow_stale,
            automatic=automatic,
            required_threshold_percent=required_threshold_percent,
            allow_interrupted_retry=allow_interrupted_retry,
        )
        if claim_state == "already_completed":
            recorded = self.playback_mgr.get_manual_generation_outcome(generation) or {}
            rec_status = str(recorded.get("status") or "delivered")
            return {
                "status": _manual_status_to_response(rec_status),
                "action": action_label,
                "converged": True,
                "manual_status": rec_status,
                "reason_code": recorded.get("reason_code"),
                "destination_outcomes": recorded.get("destination_outcomes", {}),
                "watched_at": recorded.get("watched_at"),
            }
        if claim_state != "claimed" or claimed is None:
            return {
                "status": claim_state,
                "action": action_label,
                "session_key": session_key,
                "generation": generation,
                "manual_status": manual.get("status"),
                "reason_code": claim_state,
            }

        effective_trackers = override_trackers if override_trackers is not None else manual.get("selected_trackers")
        cowatch_intended = (
            bool(override_cowatch)
            if override_cowatch is not None
            else self.playback_mgr.effective_manual_cowatch(claimed)
        )
        partner_user = manual.get("cowatch_partner") or self.config.CO_WATCH_USER
        media_obj = base_media.model_copy(
            update={"event": "manual.scrobble", "progress": 100.0, "server_type": "dashboard"}
        )
        media_obj._explicit_viewing = True
        media_obj._manual_history_action = True

        with self.playback_mgr.completion_delivery(media_obj):
            dispatch_res = await self.multi_tracker.dispatch_manual_scrobble(
                media=media_obj,
                trakt_client=self.trakt,
                selected_trackers=effective_trackers,
                watched_at=watched_at_iso,
                require_item_confirmation=True,
            )

            retry_payloads = dispatch_res.pop("retry_payloads", {})
            retryable_trackers = set(dispatch_res.get("retryable_trackers") or [])
            error_codes = dispatch_res.get("tracker_error_codes") or {}
            confirmations = dispatch_res.get("tracker_confirmations") or {}
            http_statuses = dispatch_res.get("tracker_http_statuses") or {}
            unconfirmed = set(dispatch_res.get("unconfirmed_trackers") or [])
            raw_synced = list(dispatch_res.get("synced_trackers") or [])
            for tracker in raw_synced:
                if tracker in {"trakt", "simkl"} and confirmations.get(tracker) is not True:
                    unconfirmed.add(tracker)
            confirmed_synced = [t for t in raw_synced if t not in unconfirmed]
            dispatch_res["synced_trackers"] = confirmed_synced
            dispatch_res["unconfirmed_trackers"] = sorted(unconfirmed)
            queued_trackers = list(dispatch_res.get("queued_trackers") or [])
            for tracker in retryable_trackers:
                if error_codes.get(tracker) == 429 and tracker not in queued_trackers:
                    queued_trackers.append(tracker)
            dispatch_res["queued_trackers"] = queued_trackers
            tracker_delivery = self._tracker_delivery_from_result(dispatch_res, "manual_scrobble")
            dispatch_res["status"] = self._aggregate_delivery_status(tracker_delivery)

            destination_outcomes: dict[str, Any] = {}
            for tracker in confirmed_synced:
                destination_outcomes[tracker] = {
                    "status": "delivered",
                    "item_confirmed": confirmations.get(tracker),
                    "http_status": http_statuses.get(tracker),
                }
            for tracker in unconfirmed:
                destination_outcomes[tracker] = {
                    "status": "uncertain",
                    "item_confirmed": False,
                    "http_status": http_statuses.get(tracker),
                    "retry_disposition": "manual_only",
                    "reason": str((dispatch_res.get("errors") or {}).get(tracker) or "Unconfirmed 2xx response"),
                }
            raw_errors_val = dispatch_res.get("errors")
            raw_errors: dict[str, Any] = raw_errors_val if isinstance(raw_errors_val, dict) else {}
            for tracker, err_msg in raw_errors.items():
                if tracker in destination_outcomes:
                    continue
                if tracker in retryable_trackers:
                    outcome_info = delivery_outcome(
                        {"status": "error", "code": error_codes.get(tracker)}, duplicate_sensitive=True
                    )
                    if outcome_info.retry == RetryDisposition.AUTOMATIC:
                        destination_outcomes[tracker] = {
                            "status": "queued",
                            "item_confirmed": False,
                            "http_status": error_codes.get(tracker),
                            "retry_disposition": "automatic",
                            "reason": str(err_msg),
                        }
                    else:
                        destination_outcomes[tracker] = {
                            "status": "uncertain",
                            "item_confirmed": False,
                            "http_status": error_codes.get(tracker),
                            "retry_disposition": "confirm_history",
                            "reason": str(err_msg),
                        }
                else:
                    destination_outcomes[tracker] = {
                        "status": "failed",
                        "item_confirmed": False,
                        "http_status": http_statuses.get(tracker),
                        "retry_disposition": "none",
                        "reason": str(err_msg),
                    }
            raw_skipped_val = dispatch_res.get("skipped")
            raw_skipped: dict[str, Any] = raw_skipped_val if isinstance(raw_skipped_val, dict) else {}
            for tracker, skip_info in raw_skipped.items():
                key = "mal" if tracker == "myanimelist" else tracker
                if key not in destination_outcomes:
                    destination_outcomes[key] = {
                        "status": "skipped",
                        "reason": str(skip_info.get("reason") if isinstance(skip_info, dict) else skip_info),
                    }
            if effective_trackers is not None:
                for tracker in effective_trackers:
                    key = "mal" if tracker.lower() == "myanimelist" else tracker.lower()
                    if key not in destination_outcomes:
                        destination_outcomes[key] = {
                            "status": "skipped",
                            "reason": "tracker_unavailable_or_disabled",
                        }

            cowatch_synced = False
            if cowatch_intended and is_valid_named_profile(partner_user) and _includes_trakt(effective_trackers):
                try:
                    cw_client = self.user_mgr.get_client(partner_user)
                    if cw_client is self.trakt or not cw_client.is_authenticated():
                        destination_outcomes["cowatch"] = {
                            "status": "skipped",
                            "reason": "partner_disconnected",
                        }
                    else:
                        partner_media = ParsedMedia(
                            event="manual.scrobble",
                            username=partner_user,
                            media_type=media_obj.media_type,
                            title=media_obj.title,
                            show_title=media_obj.show_title,
                            year=media_obj.year,
                            show_year=media_obj.show_year,
                            season=media_obj.season,
                            episode=media_obj.episode,
                            duration_ms=media_obj.duration_ms,
                            progress=100.0,
                            ids=dict(media_obj.ids),
                            show_ids=dict(media_obj.show_ids),
                            ids_scope=media_obj.ids_scope,
                            server_type="dashboard",
                        )
                        partner_result = await self.multi_tracker.dispatch_manual_scrobble(
                            media=partner_media,
                            trakt_client=cw_client,
                            selected_trackers=["trakt"],
                            watched_at=watched_at_iso,
                            require_item_confirmation=True,
                        )
                        p_unconfirmed = set(partner_result.get("unconfirmed_trackers") or [])
                        p_confirmations = partner_result.get("tracker_confirmations") or {}
                        p_http_statuses = partner_result.get("tracker_http_statuses") or {}
                        cowatch_synced = (
                            "trakt" in (partner_result.get("synced_trackers") or [])
                            and "trakt" not in p_unconfirmed
                            and p_confirmations.get("trakt") is True
                        )
                        if cowatch_synced:
                            destination_outcomes["cowatch"] = {
                                "status": "delivered",
                                "item_confirmed": True,
                                "http_status": p_http_statuses.get("trakt"),
                            }
                            self.metrics_registry.record_cowatch("success")
                        elif "trakt" in p_unconfirmed or (
                            "trakt" in (partner_result.get("synced_trackers") or [])
                            and p_confirmations.get("trakt") is not True
                        ):
                            destination_outcomes["cowatch"] = {
                                "status": "uncertain",
                                "item_confirmed": False,
                                "http_status": p_http_statuses.get("trakt"),
                                "retry_disposition": "manual_only",
                            }
                        else:
                            destination_outcomes["cowatch"] = {
                                "status": "failed",
                                "item_confirmed": False,
                                "reason": str((partner_result.get("errors") or {}).get("trakt") or "Co-Watch failed"),
                            }
                except Exception as exc:
                    destination_outcomes["cowatch"] = {
                        "status": "failed",
                        "item_confirmed": False,
                        "reason": str(exc)[:120],
                    }
                    self.logger.error(f"Error dual-scrobbling manual completion for @{partner_user}: {exc}")

            dest_states = {str(v.get("status") or "") for v in destination_outcomes.values()}
            if "delivered" in dest_states and not (dest_states & {"failed", "uncertain", "queued"}):
                manual_status = "delivered"
            elif "delivered" in dest_states:
                manual_status = "partial"
            elif "queued" in dest_states and not (dest_states & {"failed", "uncertain"}):
                manual_status = "completed_pending_delivery"
            elif "uncertain" in dest_states:
                manual_status = "uncertain"
            elif "failed" in dest_states:
                manual_status = "failed"
            else:
                manual_status = "skipped"

            all_skipped = manual_status == "skipped"
            if not all_skipped:
                self.record_watch_stat(media_obj)

            cowatch_status = {"synced": cowatch_synced, "target": partner_user} if cowatch_synced else None
            event_id = self.log_event(media_obj, "manual_scrobble", dispatch_res, cowatch_status=cowatch_status)

            for tracker in retryable_trackers:
                if tracker == "trakt":
                    event_type = "sync_history"
                    queue_payload = retry_payloads["trakt"]
                elif tracker == "simkl":
                    event_type = "simkl_sync_history"
                    queue_payload = {"media": media_obj.model_dump(mode="json"), "watched_at": watched_at_iso}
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
                    require_item_confirmation=True,
                )
                self.record_queue_delivery(
                    event_id,
                    event_type,
                    queue_item_id,
                    "queued" if rate_limited else "failed",
                    "Rate limited; saved for automatic retry." if rate_limited else reason,
                    1,
                )

            label_map = {
                "delivered": "Delivered",
                "partial": "Partial delivery — check Activity",
                "completed_pending_delivery": "Completed locally · delivery queued",
                "uncertain": "Uncertain delivery — check Activity",
                "failed": "Delivery failed — check Activity",
                "skipped": "Skipped",
            }
            finished_entry: dict[str, Any] = {
                "title": session.get("title") or media_obj.title,
                "username": media_obj.username,
                "player": media_obj.player or "Web Dashboard",
                "device": media_obj.device or "",
                "media_type": media_obj.media_type,
                "progress": 100.0
                if manual_status in {"delivered", "partial", "completed_pending_delivery"}
                else self._session_progress_percent(session),
                "progress_available": manual.get("mode") == "timed",
                "progress_state": manual_status,
                "duration_ms": manual.get("runtime_ms"),
                "view_offset_ms": None,
                "finished_at": self._now_epoch(),
                "trakt_url": session.get("trakt_url") or "https://trakt.tv",
                "poster_url": session.get("poster_url"),
                "backdrop_url": session.get("backdrop_url"),
                "remaining_str": label_map.get(manual_status, "Finished"),
                "scrobbled": manual_status in {"delivered", "partial"},
                "is_manual": True,
                "manual_mode": manual.get("mode"),
                "manual_status": manual_status,
                "manual_reason_code": reason_code,
                "selected_trackers": effective_trackers,
                "cowatch_intended": cowatch_intended,
                "cowatch_partner": partner_user if cowatch_intended else None,
                "destination_outcomes": destination_outcomes,
                "generation": generation,
                "activity_event_id": event_id,
            }
            self.playback_mgr.complete_manual_session(
                session_key,
                generation,
                status=manual_status,
                reason_code=reason_code,
                destination_outcomes=destination_outcomes,
                watched_at_iso=watched_at_iso,
                finished_entry=finished_entry,
            )

            if confirmed_synced or cowatch_synced:
                self.create_task(
                    self.notifier.dispatch(
                        media_obj,
                        "mark_watched",
                        cowatch_partner=partner_user if cowatch_synced else None,
                        trackers=confirmed_synced,
                    )
                )

            return {
                "status": _manual_status_to_response(manual_status),
                "action": action_label,
                "manual_status": manual_status,
                "reason_code": reason_code,
                "session_key": session_key,
                "generation": generation,
                "watched_at": watched_at_iso,
                "result": dispatch_res,
                "destination_outcomes": destination_outcomes,
                "cowatch_synced": cowatch_synced,
                "event_id": event_id,
            }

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
