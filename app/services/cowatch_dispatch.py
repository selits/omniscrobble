"""Co-Watch / household multi-profile tracker dispatch workflow."""

from __future__ import annotations

import asyncio
from datetime import timezone
from typing import TYPE_CHECKING, Any, Optional

from app.plex_parser import ParsedMedia as _ParsedMedia
from app.services.eligibility import (
    EligibilityDecision,
    blocked_media_send,
    send_with_eligibility,
)
from app.services.queue_manager import LiveCompletionRetry
from app.services.result_normalizer import (
    RetryDisposition,
    aggregate_delivery_states,
    delivery_outcome,
    normalize_result,
    trakt_history_result,
    trakt_rating_result,
)
from app.services.user_manager import is_valid_named_profile

if TYPE_CHECKING:
    from app.clients.trakt_client import TraktClient


async def execute_cowatch_sync(
    self: Any,
    parsed: _ParsedMedia,
    action: str,
    targets: Optional[list[str]] = None,
    selected_trackers: Optional[list[str]] = None,
    outcome_details: Optional[list[str]] = None,
    event_id: Optional[str] = None,
    *,
    revalidate_targets: bool = False,
    source_service: str | None = None,
    session_override: str | None = None,
) -> Any:
    """Deliver watched history or ratings to partner or household profiles.

    Dispatch to each target's authenticated cloud trackers.
    """
    if targets is not None:
        target_users = list(targets)
    else:
        resolved = self.household_mgr.resolve_targets(parsed, session_override=session_override)
        if resolved:
            target_users = resolved
        elif self.config.CO_WATCH_USER and session_override != "exclude":
            target_users = [self.config.CO_WATCH_USER]
        else:
            target_users = []

    if not target_users:
        return "skipped"

    media_eligibility = self.multi_tracker.eligibility.media(parsed)
    if not media_eligibility.eligible:
        if outcome_details is not None:
            outcome_details.append(media_eligibility.reason)
        return "skipped"

    tasks = []
    immediate_outcomes: list[str] = []
    is_rating = action == "rate"
    watched_at_ts = self.now(timezone.utc).isoformat()
    delivery_capability = "ratings" if is_rating else "history"
    trakt_action = "sync_ratings" if is_rating else "sync_history"

    def target_allowed(user: str) -> bool:
        if not is_valid_named_profile(user):
            if outcome_details is not None:
                outcome_details.append("Household delivery requires a valid named destination profile.")
            return False
        if not revalidate_targets or user in self.household_mgr.resolve_targets(
            parsed, session_override=session_override
        ):
            return True
        if outcome_details is not None:
            outcome_details.append("Current household rules no longer select this destination.")
        return False

    def write_allowed(user: str, tracker: str, capability: str, client: Any) -> bool:
        if not target_allowed(user):
            return False
        decision = self.multi_tracker.eligibility.execution(parsed, tracker, capability)
        if decision.eligible and client.is_authenticated():
            return True
        if outcome_details is not None:
            reason = decision.reason if not decision.eligible else "Destination account is no longer authenticated."
            outcome_details.append(reason)
        return False

    def send_policy(user: str, tracker: str, capability: str, client: Any) -> EligibilityDecision:
        if not write_allowed(user, tracker, capability, client):
            return EligibilityDecision(False, "Household delivery is no longer eligible.", "household_ineligible")
        return EligibilityDecision(True, "Eligible for this tracker operation.", "eligible")

    def trakt_payload() -> dict[str, Any]:
        if is_rating:
            rating_payload: dict[str, Any] = parsed.to_trakt_rating_payload()
            return rating_payload
        history_payload: dict[str, Any] = parsed.to_trakt_history_payload(watched_at=watched_at_ts)
        return history_payload

    def enqueue_household(
        payload: dict[str, Any],
        reason: str,
        user: str,
        *,
        response: Any = None,
        interrupted: bool = False,
        attempted: bool = False,
    ) -> str:
        status = "pending"
        if attempted:
            outcome = delivery_outcome(response, duplicate_sensitive=not is_rating, interrupted=interrupted)
            status = outcome.queue_status
            if outcome.retry == RetryDisposition.CONFIRM_HISTORY:
                reason = "Outcome uncertain after household delivery; retry may duplicate watch history."
        item_id = self.queue_mgr.enqueue(
            trakt_action,
            payload,
            error=reason,
            username=user,
            event_id=event_id,
            status=status,
            eligibility_media=parsed,
            source_service=source_service,
            household=True,
        )
        state = "queued" if status == "pending" else "failed"
        if event_id:
            self.activity_delivery_mgr.register_cowatch_queue(event_id, item_id, f"{user}:trakt")
            self.record_queue_delivery(event_id, trakt_action, item_id, state, reason, 1)
        return state

    async def send_household_history(
        payload: dict[str, Any], user: str, client: TraktClient
    ) -> tuple[dict[str, Any], bool, LiveCompletionRetry | None]:
        def report_retry(retry: LiveCompletionRetry) -> None:
            if event_id is not None:
                self.record_queue_delivery(event_id, retry.event_type, retry.item_id, retry.state, retry.reason, 1)

        async def send() -> tuple[dict[str, Any], bool, LiveCompletionRetry | None]:
            if (blocked := blocked_media_send()) is not None:
                return blocked, False, None
            with self.queue_mgr.reserve_live_completion(
                "sync_history",
                payload,
                parsed,
                username=user,
                event_id=event_id,
                source_service=source_service,
                watched_at=watched_at_ts,
                on_interrupted=report_retry,
                household=True,
            ) as item_id:
                try:
                    response = await client.sync_history(payload)
                    candidate = response if "added" in response else {**response, "added": {}}
                    normalized = trakt_history_result(candidate)
                except Exception as exc:
                    retry = self.queue_mgr.finish_live_completion("sync_history", item_id, interrupted=True)
                    return {"status": "error", "error": self.log_mgr.sanitize_line(str(exc))}, False, retry
                retry = self.queue_mgr.finish_live_completion(
                    "sync_history", item_id, normalized, retain_rejection=True
                )
                return normalized, normalized is not candidate, retry

        result, unmatched, retry = await send_with_eligibility(
            lambda: send_policy(user, "trakt", "history", client), send()
        )
        if retry is not None:
            report_retry(retry)
        return result, unmatched, retry

    async def sync_household_history(user: str, client: TraktClient) -> str:
        response, unmatched, retry = await send_household_history(trakt_payload(), user, client)
        if unmatched and parsed.media_type == "episode" and parsed.ids:
            # Discard the superseded episode-ID rejection before running the show/season/episode fallback.
            if retry is not None:
                self.queue_mgr.discard_item(retry.item_id)
            fallback_media = parsed.model_copy(update={"ids": {}})
            payload = fallback_media.to_trakt_history_payload(watched_at=watched_at_ts)
            response, unmatched, retry = await send_household_history(payload, user, client)
        state = retry.state if retry is not None else normalize_result(response).state
        http_status: int | None = None
        if isinstance(response, dict):
            for key in ("status", "status_code", "http_status"):
                val = response.get(key)
                if isinstance(val, int) and not isinstance(val, bool):
                    http_status = val
                    break
        if http_status is None:
            client_status = getattr(client, "last_http_status", None)
            if isinstance(client_status, int) and not isinstance(client_status, bool):
                http_status = client_status
        code_label = str(http_status) if http_status is not None else "unknown"
        if state == "success":
            self.logger.info(
                self.log_mgr.sanitize_line(
                    f"Trakt watch-mark delivered (scope=partner account=@{user} "
                    f"http_status={code_label}): {parsed.title}"
                )
            )
        elif state == "queued":
            self.logger.warning(
                self.log_mgr.sanitize_line(
                    f"Trakt watch-mark queued (scope=partner account=@{user} http_status={code_label}): {parsed.title}"
                )
            )
        elif state == "skipped":
            skip_reason = str(response.get("reason") or "ineligible") if isinstance(response, dict) else "ineligible"
            self.logger.info(
                self.log_mgr.sanitize_line(
                    f"Trakt watch-mark skipped (scope=partner account=@{user} reason={skip_reason}): {parsed.title}"
                )
            )
        else:
            fail_detail = (
                "Trakt could not match this episode by ID or show/season/episode."
                if unmatched and parsed.media_type == "episode"
                else str(response.get("error") or "Household Trakt history delivery failed.")
            )
            log_fn = self.logger.warning if http_status in (401, 404, 422, 429) else self.logger.error
            log_fn(
                self.log_mgr.sanitize_line(
                    f"Trakt watch-mark failed (scope=partner account=@{user} "
                    f"http_status={code_label}): {parsed.title} ({fail_detail})"
                )
            )
        if state == "failed" and outcome_details is not None:
            reason = (
                "Trakt could not match this episode by ID or show/season/episode."
                if unmatched and parsed.media_type == "episode"
                else str(response.get("error") or "Household Trakt history delivery failed.")
            )
            outcome_details.append(reason)
        if state == "failed":
            self.create_task(
                self.notifier.send_failure_alert(
                    parsed,
                    "Trakt",
                    str(response.get("error") or "Household history delivery failed"),
                    user=parsed.username,
                    operation="watch_history",
                    result=response,
                    operation_id=event_id,
                    is_household=True,
                    account_scope=user,
                )
            )
        if state in {"success", "queued", "failed"}:
            self.metrics_registry.record_cowatch(state)
        return state

    async def track_outcome(call: Any, user: str, tracker: str) -> Any:
        try:
            status = await call
        except Exception:
            if event_id:
                self.activity_delivery_mgr.update_cowatch_destination(event_id, f"{user}:{tracker}", "failed")
            raise
        if event_id:
            self.activity_delivery_mgr.update_cowatch_destination(event_id, f"{user}:{tracker}", status)
        return status

    for target_user in target_users:
        if not target_allowed(target_user):
            continue
        # Recheck destination policy at the write boundary even when the
        # caller selected explicit trackers or this is an implicit route.
        # 1. Partner/Profile Trakt
        cw_trakt = self.user_mgr.get_client(target_user)
        trakt_eligible = self.multi_tracker.eligibility.destination(
            "trakt", delivery_capability, parsed.media_type
        ).eligible
        if (
            (selected_trackers is None or "trakt" in selected_trackers)
            and trakt_eligible
            and cw_trakt
            and cw_trakt.is_authenticated()
            and getattr(cw_trakt, "_reauth_required", False) is not True
        ):

            async def _sync_trakt(u: str = target_user, client: Any = cw_trakt) -> str:
                if not write_allowed(u, "trakt", delivery_capability, client):
                    self.logger.info(
                        self.log_mgr.sanitize_line(
                            f"Trakt {delivery_capability} skipped "
                            f"(scope=partner account=@{u} reason=policy_denied): {parsed.title}"
                        )
                    )
                    return "skipped"
                if not is_rating:
                    return await sync_household_history(u, client)
                payload = trakt_payload()
                try:
                    request = client.sync_ratings(payload)
                    res = await send_with_eligibility(
                        lambda: send_policy(u, "trakt", delivery_capability, client),
                        request,
                    )
                    if isinstance(res, dict) and res.get("send_blocked") is True:
                        self.logger.info(
                            self.log_mgr.sanitize_line(
                                f"Trakt rating skipped (scope=partner account=@{u} reason=send_blocked): {parsed.title}"
                            )
                        )
                        return "skipped"
                    if isinstance(res, dict):
                        res = trakt_rating_result(res)
                    rating_status: int | None = None
                    if isinstance(res, dict):
                        for key in ("status", "status_code", "http_status"):
                            val = res.get(key)
                            if isinstance(val, int) and not isinstance(val, bool):
                                rating_status = val
                                break
                    if rating_status is None:
                        client_status = getattr(client, "last_http_status", None)
                        if isinstance(client_status, int) and not isinstance(client_status, bool):
                            rating_status = client_status
                    code_label = str(rating_status) if rating_status is not None else "unknown"
                    if self.is_temporary_error(res):
                        state = enqueue_household(payload, str(res.get("error", "")), u, response=res, attempted=True)
                        self.logger.warning(
                            self.log_mgr.sanitize_line(
                                f"Trakt rating {state} (scope=partner account=@{u} "
                                f"http_status={code_label}): {parsed.title}"
                            )
                        )
                        self.metrics_registry.record_cowatch(state)
                        return state
                    if isinstance(res, dict) and res.get("error") == "Trakt did not match the rated item.":
                        reason = "Trakt could not match media for this rating."
                        self.logger.warning(
                            self.log_mgr.sanitize_line(
                                f"Trakt rating failed (scope=partner account=@{u} "
                                f"http_status={code_label}): {parsed.title} ({reason})"
                            )
                        )
                        if outcome_details is not None:
                            outcome_details.append(reason)
                        self.metrics_registry.record_cowatch("failed")
                        return "failed"
                    if isinstance(res, dict) and normalize_result(res).state == "failed":
                        err_msg = str(res.get("error") or res.get("retry_blocked") or "Trakt sync failed")
                        log_fn = self.logger.warning if rating_status in (401, 404, 422, 429) else self.logger.error
                        log_fn(
                            self.log_mgr.sanitize_line(
                                f"Trakt rating failed (scope=partner account=@{u} "
                                f"http_status={code_label}): {parsed.title} ({err_msg})"
                            )
                        )
                        if outcome_details is not None:
                            outcome_details.append(err_msg)
                        if res.get("retry_blocked") or res.get("status") == "error":
                            state = enqueue_household(
                                payload,
                                err_msg,
                                u,
                                response=res,
                                attempted=True,
                            )
                            self.metrics_registry.record_cowatch(state)
                            return state
                        self.metrics_registry.record_cowatch("failed")
                        return "failed"
                    else:
                        self.logger.info(
                            self.log_mgr.sanitize_line(
                                f"Trakt rating delivered (scope=partner account=@{u} "
                                f"http_status={code_label}): {parsed.title}"
                            )
                        )
                        self.metrics_registry.record_cowatch("success")
                        return "success"
                except Exception as e:
                    self.logger.error(
                        self.log_mgr.sanitize_line(
                            f"Trakt rating failed (scope=partner account=@{u} http_status=error): {parsed.title} ({e})"
                        )
                    )
                    if outcome_details is not None:
                        outcome_details.append(str(e))
                    state = enqueue_household(payload, str(e), u, attempted=True, interrupted=True)
                    self.metrics_registry.record_cowatch(state)
                    return state

            tasks.append(track_outcome(_sync_trakt(), target_user, "trakt"))
        elif (selected_trackers is None or "trakt" in selected_trackers) and trakt_eligible:
            admission = self.multi_tracker.eligibility.execution(parsed, "trakt", delivery_capability)
            if admission.eligible:
                reauth_needed = bool(cw_trakt and getattr(cw_trakt, "_reauth_required", False) is True)
                skip_code = "needs_reauth" if reauth_needed else "missing_token"
                queue_reason = (
                    "Co-Watch target Trakt profile requires reauthorization"
                    if reauth_needed
                    else "Co-Watch target Trakt profile is not authenticated"
                )
                self.logger.warning(
                    self.log_mgr.sanitize_line(
                        f"Trakt {delivery_capability} skipped/queued "
                        f"(scope=partner account=@{target_user} reason={skip_code}): {parsed.title} "
                        f"({queue_reason})"
                    )
                )
                state = enqueue_household(trakt_payload(), queue_reason, target_user)
                self.metrics_registry.record_cowatch(state)
                immediate_outcomes.append(state)
            elif outcome_details is not None:
                outcome_details.append(admission.reason)

        # 2. Partner/Profile Simkl
        cw_simkl = self.user_mgr.get_tracker_client(target_user, "simkl")
        simkl_eligible = self.multi_tracker.eligibility.destination(
            "simkl", delivery_capability, parsed.media_type
        ).eligible
        if (
            (selected_trackers is None or "simkl" in selected_trackers)
            and simkl_eligible
            and cw_simkl
            and cw_simkl.is_authenticated()
            and getattr(cw_simkl, "_reauth_required", False) is not True
        ):

            async def _sync_simkl(u: str = target_user, client: Any = cw_simkl) -> str:
                if not write_allowed(u, "simkl", delivery_capability, client):
                    return "skipped"
                try:
                    self.logger.info(
                        self.log_mgr.sanitize_line(
                            f"Household sync triggering for profile @{u} (Simkl): {parsed.title}"
                        )
                    )
                    if is_rating:
                        response = await send_with_eligibility(
                            lambda: send_policy(u, "simkl", "ratings", client),
                            client.sync_ratings(parsed, rating=int(parsed.rating or 10)),
                        )
                        return str(self._tracker_result_state(response))
                    if client is self.simkl:
                        return "skipped"

                    def report_retry(retry: LiveCompletionRetry) -> None:
                        if event_id is not None:
                            self.record_queue_delivery(
                                event_id, retry.event_type, retry.item_id, retry.state, retry.reason, 1
                            )

                    response, retry = await send_with_eligibility(
                        lambda: send_policy(u, "simkl", "history", client),
                        self.queue_mgr.send_simkl_completion(
                            parsed,
                            lambda: client.sync_history(parsed, watched_at=watched_at_ts),
                            native_stop=False,
                            watched_at=watched_at_ts,
                            event_id=event_id,
                            on_interrupted=report_retry,
                            household_profile=u,
                            source_service=source_service,
                        ),
                    )
                    if retry is not None:
                        report_retry(retry)
                        return str(retry.state)
                    simkl_state = self._tracker_result_state(response)
                    if simkl_state == "failed":
                        self.create_task(
                            self.notifier.send_failure_alert(
                                parsed,
                                "Simkl",
                                str(response.get("error") or "Household Simkl sync failed"),
                                user=parsed.username,
                                operation="watch_history",
                                result=response,
                                operation_id=event_id,
                                is_household=True,
                                account_scope=u,
                            )
                        )
                    return str(simkl_state)
                except Exception as e:
                    self.logger.warning(self.log_mgr.sanitize_line(f"Error during household Simkl sync for @{u}: {e}"))
                    self.create_task(
                        self.notifier.send_failure_alert(
                            parsed,
                            "Simkl",
                            str(e),
                            user=parsed.username,
                            operation="watch_history",
                            result={"status": "error", "error": str(e), "interrupted": True},
                            operation_id=event_id,
                            is_household=True,
                            account_scope=u,
                        )
                    )
                    return "failed"

            tasks.append(track_outcome(_sync_simkl(), target_user, "simkl"))
        elif (
            (selected_trackers is None or "simkl" in selected_trackers)
            and simkl_eligible
            and not is_rating
            and cw_simkl
            and cw_simkl is not self.simkl
            and cw_simkl.is_authenticated()
            and getattr(cw_simkl, "_reauth_required", False) is True
            and target_allowed(target_user)
        ):
            admission = self.multi_tracker.eligibility.execution(parsed, "simkl", "history")
            if admission.eligible:
                simkl_reason = "Co-Watch target Simkl profile requires reauthorization"
                self.logger.warning(
                    self.log_mgr.sanitize_line(
                        f"Household profile @{target_user} Simkl requires reauthorization. Queued history."
                    )
                )
                item_id = self.queue_mgr.enqueue(
                    "simkl_sync_history",
                    self.queue_mgr._simkl_completion_payload(parsed, watched_at_ts),
                    error=simkl_reason,
                    username=target_user,
                    event_id=event_id,
                    status="pending",
                    eligibility_media=parsed,
                    source_service=source_service,
                    household=True,
                )
                if event_id:
                    self.activity_delivery_mgr.register_cowatch_queue(event_id, item_id, f"{target_user}:simkl")
                    self.record_queue_delivery(event_id, "simkl_sync_history", item_id, "queued", simkl_reason, 1)
                self.metrics_registry.record_cowatch("queued")
                immediate_outcomes.append("queued")
            elif outcome_details is not None:
                outcome_details.append(admission.reason)

        # 3. Partner/Profile Anime Trackers (AniList & MAL)
        cw_anilist = self.user_mgr.get_tracker_client(target_user, "anilist")
        cw_mal = self.user_mgr.get_tracker_client(target_user, "mal")
        anime_capability = "ratings" if action == "rate" else "progress"
        anilist_eligible = self.multi_tracker.eligibility.destination(
            "anilist", anime_capability, parsed.media_type
        ).eligible
        mal_eligible = self.multi_tracker.eligibility.destination("mal", anime_capability, parsed.media_type).eligible
        ani_auth = bool(
            (selected_trackers is None or "anilist" in selected_trackers)
            and anilist_eligible
            and cw_anilist
            and cw_anilist.is_authenticated()
        )
        mal_auth = bool(
            (selected_trackers is None or "mal" in selected_trackers)
            and mal_eligible
            and cw_mal
            and cw_mal.is_authenticated()
        )

        if ani_auth or mal_auth:

            async def _sync_anime(
                u: str = target_user,
                a_auth: bool = ani_auth,
                m_auth: bool = mal_auth,
                c_ani: Any = cw_anilist,
                c_mal: Any = cw_mal,
            ) -> str:
                try:
                    if not is_rating:
                        viewing_decision = self.multi_tracker.eligibility.live_viewing(parsed)
                        if not viewing_decision.eligible:
                            if outcome_details is not None:
                                outcome_details.append(viewing_decision.reason)
                            return "skipped"
                    resolved_anime = await self.anime_resolver.resolve(parsed)
                    if not resolved_anime or not resolved_anime.get("is_anime"):
                        return "skipped"
                    sent = False
                    if a_auth and write_allowed(u, "anilist", anime_capability, c_ani):
                        if is_rating:
                            await c_ani.update_rating(resolved_anime["anilist_id"], float(parsed.rating or 10))
                            sent = True
                        else:
                            outcome = await self.multi_tracker.eligibility.send_anime_progress(
                                parsed,
                                "anilist",
                                resolved_anime,
                                lambda: c_ani.update_progress(
                                    resolved_anime["anilist_id"],
                                    resolved_anime["episode_number"],
                                    resolved_anime.get("episodes"),
                                ),
                                check=lambda: send_policy(u, "anilist", anime_capability, c_ani),
                            )
                            blocked = isinstance(outcome, dict) and outcome.get("send_blocked") is True
                            if blocked and outcome_details is not None:
                                outcome_details.append(outcome["reason"])
                            sent = not blocked
                    if m_auth and resolved_anime.get("mal_id") and write_allowed(u, "mal", anime_capability, c_mal):
                        if is_rating:
                            await c_mal.update_rating(resolved_anime["mal_id"], int(parsed.rating or 10))
                            sent = True
                        else:
                            outcome = await self.multi_tracker.eligibility.send_anime_progress(
                                parsed,
                                "mal",
                                resolved_anime,
                                lambda: c_mal.update_progress(
                                    resolved_anime["mal_id"],
                                    resolved_anime["episode_number"],
                                    resolved_anime.get("episodes"),
                                ),
                                check=lambda: send_policy(u, "mal", anime_capability, c_mal),
                            )
                            blocked = isinstance(outcome, dict) and outcome.get("send_blocked") is True
                            if blocked and outcome_details is not None:
                                outcome_details.append(outcome["reason"])
                            sent = sent or not blocked
                    return "success" if sent else "skipped"
                except Exception as e:
                    self.logger.warning(self.log_mgr.sanitize_line(f"Error during household anime sync for @{u}: {e}"))
                    return "failed"

            tasks.append(track_outcome(_sync_anime(), target_user, "anime"))

    if tasks:
        results = await asyncio.gather(*tasks, return_exceptions=True)
        immediate_outcomes.extend("failed" if isinstance(result, BaseException) else result for result in results)

    outcomes = [outcome for outcome in immediate_outcomes if outcome in {"success", "queued", "failed"}]
    return aggregate_delivery_states(outcomes, household=True)
