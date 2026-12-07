"""Multi-tracker coordination service for Omniscrobble.

Dispatches scrobble, rating, and history removal (unscrobble) events across
categorized tracking platforms:
- Universal: Trakt.tv, Simkl, TMDb
- Anime: AniList, MyAnimeList, Kitsu
- Social Diaries: Letterboxd, Serializd
- Lists & Ratings: MDBList

With decoupled resilience, dynamic enablement toggles, domain isolation, and failure alerting.
"""

from __future__ import annotations

import asyncio
import copy
import logging
from datetime import datetime, timezone
from typing import Any, Optional

from app.clients.anilist_client import AniListClient
from app.clients.kitsu_client import KitsuClient
from app.clients.letterboxd_client import LetterboxdClient
from app.clients.mal_client import MyAnimeListClient
from app.clients.mdblist_client import MDBListClient
from app.clients.serializd_client import SerializdClient
from app.clients.simkl_client import SimklClient
from app.clients.tmdb_client import TMDbClient
from app.clients.trakt_client import TraktClient
from app.clocks import Clock, Sleep, resolve_clock, resolve_sleep
from app.config import Config
from app.plex_parser import ParsedMedia
from app.services.anime_resolver import AnimeResolver
from app.services.eligibility import EligibilityPolicy
from app.services.result_normalizer import normalize_result
from app.services.tracker_adapters import SimklDeliveryAdapter, TraktDeliveryAdapter
from app.services.tracker_capabilities import TRACKER_REGISTRY, capability_skip_reason
from app.transports import TransportFactory

logger = logging.getLogger("omniscrobble.multi_tracker")


class MultiTrackerManager:
    """Coordinates scrobbles, ratings, and diary entries across categorized cloud trackers."""

    def __init__(
        self,
        config: type[Config] = Config,
        simkl_client: Optional[SimklClient] = None,
        anilist_client: Optional[AniListClient] = None,
        mal_client: Optional[MyAnimeListClient] = None,
        kitsu_client: Optional[KitsuClient] = None,
        tmdb_client: Optional[TMDbClient] = None,
        letterboxd_client: Optional[LetterboxdClient] = None,
        serializd_client: Optional[SerializdClient] = None,
        mdblist_client: Optional[MDBListClient] = None,
        anime_resolver: Optional[AnimeResolver] = None,
        *,
        settings=None,
        eligibility_policy: EligibilityPolicy | None = None,
        notifier_service=None,
        task_factory=None,
        clock: Clock | None = None,
        transport_factory: TransportFactory | None = None,
        sleep: Sleep | None = None,
    ) -> None:
        self._transport_factory = transport_factory
        self._sleep = resolve_sleep(sleep)
        self._clock = resolve_clock(clock)
        self.config = config
        self.task_factory = task_factory or asyncio.create_task
        self._settings = settings
        self.eligibility = eligibility_policy or EligibilityPolicy(
            media_filter=self.settings.is_media_allowed,
            tracker_enabled=lambda tracker: self.settings.is_tracker_enabled(tracker),
        )
        self._notifier = notifier_service
        self.simkl_client = simkl_client or SimklClient(
            config=config, clock=self._clock, transport_factory=self._transport_factory
        )
        self.anilist_client = anilist_client or AniListClient(config=config, transport_factory=self._transport_factory)
        self.mal_client = mal_client or MyAnimeListClient(config=config, transport_factory=self._transport_factory)
        self.kitsu_client = kitsu_client or KitsuClient(config=config, transport_factory=self._transport_factory)
        self.tmdb_client = tmdb_client or TMDbClient(
            config=config, transport_factory=self._transport_factory, sleep=self._sleep
        )
        self.letterboxd_client = letterboxd_client or LetterboxdClient(
            config=config,
            clock=self._clock,
            eligibility_policy=self.eligibility,
        )
        self.serializd_client = serializd_client or SerializdClient(
            config=config, transport_factory=self._transport_factory
        )
        self.mdblist_client = mdblist_client or MDBListClient(config=config, transport_factory=self._transport_factory)
        self.anime_resolver = anime_resolver or AnimeResolver(
            config=config,
            anilist_client=self.anilist_client,
            mal_client=self.mal_client,
            kitsu_client=self.kitsu_client,
            transport_factory=self._transport_factory,
        )

    @property
    def settings(self):
        if self._settings is not None:
            return self._settings
        from app.services.settings_manager import settings_mgr

        return settings_mgr

    @property
    def notifier(self):
        if self._notifier is not None:
            return self._notifier
        from app.services.notifier import notifier

        return notifier

    def get_registered_trackers(self) -> dict[str, dict[str, Any]]:
        """Return the capability registry of all supported trackers."""
        return copy.deepcopy(TRACKER_REGISTRY)

    @staticmethod
    def capability_skip_reason(tracker_id: str, capability: str, media_type: Optional[str] = None) -> Optional[str]:
        return capability_skip_reason(tracker_id, capability, media_type)

    def _write_allowed(self, media: ParsedMedia, tracker: str, capability: str, skipped: dict[str, Any]) -> bool:
        decision = self.eligibility.execution(media, tracker, capability)
        if decision.code == "media_filtered":
            skipped[tracker] = {"status": "skipped", "reason": decision.reason}
        return decision.eligible

    async def dispatch_scrobble(
        self,
        action: str,
        media: ParsedMedia,
        trakt_client: TraktClient,
        progress: float,
        selected_trackers: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        """Dispatch playback scrobble action (start, pause, stop, scrobble) across active trackers.
        Real-time actions (start, pause, stop < threshold) route only to realtime trackers (Trakt, Simkl).
        Completion actions (scrobble, stop >= threshold) route to categorized diary and list trackers.
        """
        media_decision = self.eligibility.media(media)
        if not media_decision.eligible:
            return {"status": "skipped", "reason": media_decision.reason, "trackers": [], "skipped": {}}

        all_target_keys = ["trakt", "simkl", "tmdb", "anilist", "mal", "kitsu", "letterboxd", "serializd", "mdblist"]
        targets = [t.lower() for t in (selected_trackers if selected_trackers is not None else all_target_keys)]
        if "myanimelist" in targets and "mal" not in targets:
            targets.append("mal")

        threshold = self.config.get_threshold(media.media_type)
        is_completion = action == "scrobble" or (action == "stop" and progress >= threshold)
        playback_capability = "history" if is_completion else "realtime_playback"

        results: dict[str, Any] = {
            "action": action,
            "media": f"{media.show_title or media.title} ({media.year or 'N/A'})",
            "progress": round(progress, 1),
            "trackers": [],
            "trakt": None,
            "simkl": None,
            "tmdb": None,
            "anilist": None,
            "myanimelist": None,
            "kitsu": None,
            "letterboxd": None,
            "serializd": None,
            "mdblist": None,
            "is_anime": False,
            "skipped": {},
        }

        if action in ("start", "pause"):
            for target in targets:
                reason = self.capability_skip_reason(target, "realtime_playback", media.media_type)
                if reason:
                    results["skipped"]["mal" if target == "myanimelist" else target] = {
                        "status": "skipped",
                        "reason": reason,
                    }
        elif action == "rate":
            for target in targets:
                reason = self.capability_skip_reason(target, "ratings", media.media_type)
                if reason:
                    results["skipped"]["mal" if target == "myanimelist" else target] = {
                        "status": "skipped",
                        "reason": reason,
                    }
        elif action == "stop" and progress < threshold:
            for target in targets:
                if target not in ("trakt", "simkl"):
                    results["skipped"]["mal" if target == "myanimelist" else target] = {
                        "status": "skipped",
                        "reason": "Playback is below the completion threshold; no watched history was sent.",
                    }
        elif action in ("scrobble", "stop"):
            operation_by_tracker = {
                "trakt": "history",
                "simkl": "history",
                "tmdb": "watchlist",
                "anilist": "progress",
                "mal": "progress",
                "myanimelist": "progress",
                "kitsu": "progress",
                "letterboxd": "history",
                "serializd": "history",
                "mdblist": "watchlist",
            }
            for target in targets:
                required = operation_by_tracker.get(target)
                reason = self.capability_skip_reason(target, required, media.media_type) if required else None
                if reason:
                    results["skipped"]["mal" if target == "myanimelist" else target] = {
                        "status": "skipped",
                        "reason": reason,
                    }

        # -------------------------------------------------------------
        # 1. Universal Real-Time Trackers: Trakt
        # -------------------------------------------------------------
        if (
            "trakt" in targets
            and self._write_allowed(media, "trakt", playback_capability, results["skipped"])
            and trakt_client.is_authenticated()
        ):
            results["trackers"].append("trakt")
            try:
                phase = action if action in {"start", "pause"} else "stop"
                trakt_res = await self.eligibility.send(
                    media,
                    "trakt",
                    playback_capability,
                    TraktDeliveryAdapter(trakt_client).playback(phase, media, progress),
                )
                results["trakt"] = trakt_res

                if isinstance(trakt_res, dict) and trakt_res.get("status") == "error":
                    err_msg = str(trakt_res.get("error", "Unknown Trakt error"))
                    self.task_factory(
                        self.notifier.send_failure_alert(
                            media, "Trakt", err_msg, user=media.username, is_retryable=False
                        )
                    )
            except Exception as e:
                logger.error("Trakt scrobble dispatch failed: %s", e)
                results["trakt"] = {"status": "error", "error": str(e)}
                self.task_factory(
                    self.notifier.send_failure_alert(media, "Trakt", str(e), user=media.username, is_retryable=False)
                )

        # -------------------------------------------------------------
        # 2. Universal Real-Time Trackers: Simkl
        # -------------------------------------------------------------
        if (
            "simkl" in targets
            and self._write_allowed(media, "simkl", playback_capability, results["skipped"])
            and self.simkl_client.is_enabled()
            and self.simkl_client.is_authenticated()
        ):
            results["trackers"].append("simkl")
            try:
                phase = action if action in {"start", "pause"} else "stop"
                simkl_res = await self.eligibility.send(
                    media,
                    "simkl",
                    playback_capability,
                    SimklDeliveryAdapter(self.simkl_client).playback(phase, media, progress),
                )
                results["simkl"] = simkl_res

                if isinstance(simkl_res, dict) and simkl_res.get("status") == "error":
                    err_msg = str(simkl_res.get("error", "Simkl error"))
                    self.task_factory(
                        self.notifier.send_failure_alert(
                            media, "Simkl", err_msg, user=media.username, is_retryable=False
                        )
                    )
            except Exception as e:
                logger.error("Simkl scrobble dispatch failed: %s", e)
                results["simkl"] = {"status": "error", "error": str(e)}
                self.task_factory(
                    self.notifier.send_failure_alert(media, "Simkl", str(e), user=media.username, is_retryable=False)
                )

        # -------------------------------------------------------------
        # 3. Completion-Only & Diary Trackers
        # -------------------------------------------------------------
        if is_completion:
            # A. Letterboxd (Movies Only)
            if (
                media.media_type == "movie"
                and "letterboxd" in targets
                and self._write_allowed(media, "letterboxd", "history", results["skipped"])
            ):
                results["trackers"].append("letterboxd")
                try:
                    lb_res = await self.letterboxd_client.log_movie_entry(
                        title=media.title,
                        year=media.year,
                        rating=media.rating,
                        imdb_id=media.ids.get("imdb"),
                        tmdb_id=media.ids.get("tmdb"),
                        eligibility_media=media,
                    )
                    results["letterboxd"] = lb_res
                except Exception as e:
                    logger.error("Letterboxd diary dispatch failed: %s", e)
                    results["letterboxd"] = {"status": "error", "error": str(e)}

            # B. Serializd (TV Shows & Episodes Only)
            if (
                media.media_type in ("episode", "show")
                and "serializd" in targets
                and self._write_allowed(media, "serializd", "history", results["skipped"])
                and self.serializd_client.is_configured()
            ):
                results["trackers"].append("serializd")
                try:
                    ser_res = await self.eligibility.send(
                        media,
                        "serializd",
                        "history",
                        self.serializd_client.log_episode(
                            show_title=media.show_title or media.title,
                            season=media.season or 1,
                            episode=media.episode or 1,
                            tmdb_id=media.ids.get("tmdb"),
                            rating=media.rating,
                        ),
                    )
                    if isinstance(ser_res, dict) and ser_res.get("send_blocked") is True:
                        results["trackers"].remove("serializd")
                        results["skipped"]["serializd"] = ser_res
                    results["serializd"] = ser_res
                except Exception as e:
                    logger.error("Serializd dispatch failed: %s", e)
                    results["serializd"] = {"status": "error", "error": str(e)}

            # C. TMDb (Watchlist Sync on Completion)
            if "tmdb" in targets and self.tmdb_client.is_configured() and media.ids.get("tmdb"):
                tmdb_decision = self.eligibility.viewing_triggered(media, "tmdb", "watchlist")
                if not tmdb_decision.eligible:
                    results["skipped"]["tmdb"] = {"status": "skipped", "reason": tmdb_decision.reason}
                else:
                    results["trackers"].append("tmdb")
                    try:
                        tmdb_res = await self.eligibility.send_viewing_triggered(
                            media,
                            "tmdb",
                            "watchlist",
                            self.tmdb_client.sync_watchlist(
                                media_type=media.media_type,
                                tmdb_id=media.ids["tmdb"],
                                watchlist=True,
                            ),
                        )
                        if isinstance(tmdb_res, dict) and tmdb_res.get("send_blocked") is True:
                            results["trackers"].remove("tmdb")
                            results["skipped"]["tmdb"] = tmdb_res
                        results["tmdb"] = tmdb_res
                    except Exception as e:
                        logger.error("TMDb dispatch failed: %s", e)
                        results["tmdb"] = {"status": "error", "error": str(e)}

            # D. MDBList (Watchlist Ingestion on Completion)
            if "mdblist" in targets and self.mdblist_client.is_configured() and (
                media.ids.get("imdb") or media.ids.get("tmdb")
            ):
                mdb_decision = self.eligibility.viewing_triggered(media, "mdblist", "watchlist")
                if not mdb_decision.eligible:
                    results["skipped"]["mdblist"] = {"status": "skipped", "reason": mdb_decision.reason}
                else:
                    results["trackers"].append("mdblist")
                    try:
                        mdb_res = await self.eligibility.send_viewing_triggered(
                            media,
                            "mdblist",
                            "watchlist",
                            self.mdblist_client.add_to_watchlist(
                                media_type=media.media_type,
                                imdb_id=media.ids.get("imdb"),
                                tmdb_id=media.ids.get("tmdb"),
                            ),
                        )
                        if isinstance(mdb_res, dict) and mdb_res.get("send_blocked") is True:
                            results["trackers"].remove("mdblist")
                            results["skipped"]["mdblist"] = mdb_res
                        results["mdblist"] = mdb_res
                    except Exception as e:
                        logger.error("MDBList dispatch failed: %s", e)
                        results["mdblist"] = {"status": "error", "error": str(e)}

            # ---------------------------------------------------------
            # 4. Anime Trackers (AniList, MyAnimeList, Kitsu)
            # ---------------------------------------------------------
            try:
                anime_viewing = self.eligibility.live_viewing(media)
                if not anime_viewing.eligible:
                    for tracker_key in ("anilist", "mal", "kitsu"):
                        if tracker_key in targets or (tracker_key == "mal" and "myanimelist" in targets):
                            results["skipped"][tracker_key] = {
                                "status": "skipped",
                                "reason": anime_viewing.reason,
                            }
                    resolved_anime = None
                else:
                    resolved_anime = await self.anime_resolver.resolve(media)
                if resolved_anime and resolved_anime.get("is_anime"):
                    results["is_anime"] = True
                    results["anime_info"] = resolved_anime

                    # AniList
                    if (
                        "anilist" in targets
                        and self._write_allowed(media, "anilist", "progress", results["skipped"])
                        and self.anilist_client.is_enabled()
                        and self.anilist_client.is_authenticated()
                    ):
                        results["trackers"].append("anilist")
                        try:
                            ani_res = await self.eligibility.send_anime_progress(
                                media,
                                "anilist",
                                resolved_anime,
                                lambda: self.anilist_client.update_progress(
                                    media_id=resolved_anime["anilist_id"],
                                    episode=resolved_anime.get("episode_number") or media.episode or 1,
                                    total_episodes=resolved_anime.get("episodes"),
                                ),
                            )
                            if isinstance(ani_res, dict) and ani_res.get("send_blocked") is True:
                                results["trackers"].remove("anilist")
                                results["skipped"]["anilist"] = ani_res
                            results["anilist"] = ani_res
                            if isinstance(ani_res, dict) and ani_res.get("status") == "error":
                                err_msg = str(ani_res.get("errors", "AniList error"))
                                self.task_factory(
                                    self.notifier.send_failure_alert(
                                        media, "AniList", err_msg, user=media.username, is_retryable=False
                                    )
                                )
                        except Exception as e:
                            logger.error("AniList progress dispatch failed: %s", e)
                            results["anilist"] = {"status": "error", "error": str(e)}

                    # MyAnimeList
                    if (
                        ("mal" in targets or "myanimelist" in targets)
                        and self._write_allowed(media, "mal", "progress", results["skipped"])
                        and self.mal_client.is_enabled()
                        and self.mal_client.is_authenticated()
                        and resolved_anime.get("mal_id")
                    ):
                        results["trackers"].append("myanimelist")
                        try:
                            mal_res = await self.eligibility.send_anime_progress(
                                media,
                                "mal",
                                resolved_anime,
                                lambda: self.mal_client.update_progress(
                                    anime_id=resolved_anime["mal_id"],
                                    episode=resolved_anime.get("episode_number") or media.episode or 1,
                                    total_episodes=resolved_anime.get("episodes"),
                                ),
                            )
                            if isinstance(mal_res, dict) and mal_res.get("send_blocked") is True:
                                results["trackers"].remove("myanimelist")
                                results["skipped"]["myanimelist"] = mal_res
                            results["myanimelist"] = mal_res
                            if isinstance(mal_res, dict) and mal_res.get("status") == "error":
                                err_msg = str(mal_res.get("error", "MAL error"))
                                self.task_factory(
                                    self.notifier.send_failure_alert(
                                        media, "MyAnimeList", err_msg, user=media.username, is_retryable=False
                                    )
                                )
                        except Exception as e:
                            logger.error("MAL progress dispatch failed: %s", e)
                            results["myanimelist"] = {"status": "error", "error": str(e)}

                    # Kitsu
                    if (
                        "kitsu" in targets
                        and self._write_allowed(media, "kitsu", "progress", results["skipped"])
                        and self.kitsu_client.is_configured()
                        and resolved_anime.get("kitsu_id")
                    ):
                        results["trackers"].append("kitsu")
                        try:
                            kit_res = await self.eligibility.send_anime_progress(
                                media,
                                "kitsu",
                                resolved_anime,
                                lambda: self.kitsu_client.update_progress(
                                    anime_id=resolved_anime["kitsu_id"],
                                    episode_number=resolved_anime.get("episode_number") or media.episode or 1,
                                    total_episodes=resolved_anime.get("episodes"),
                                ),
                            )
                            if isinstance(kit_res, dict) and kit_res.get("send_blocked") is True:
                                results["trackers"].remove("kitsu")
                                results["skipped"]["kitsu"] = kit_res
                            results["kitsu"] = kit_res
                        except Exception as e:
                            logger.error("Kitsu progress dispatch failed: %s", e)
                            results["kitsu"] = {"status": "error", "error": str(e)}
            except Exception as e:
                logger.error("Anime scrobble resolution failed: %s", e)

        return results

    async def dispatch_manual_scrobble(
        self,
        media: ParsedMedia,
        trakt_client: TraktClient,
        selected_trackers: Optional[list[str]] = None,
        watched_at: Optional[str] = None,
    ) -> dict[str, Any]:
        """Manually mark media as watched across chosen or all active cloud trackers."""

        media_decision = self.eligibility.media(media)
        if not media_decision.eligible:
            return {"status": "skipped", "reason": media_decision.reason, "trackers": [], "skipped": {}}
        all_target_keys = ["trakt", "simkl", "tmdb", "anilist", "mal", "kitsu", "letterboxd", "serializd", "mdblist"]
        targets = [t.lower() for t in (selected_trackers if selected_trackers is not None else all_target_keys)]
        if "myanimelist" in targets and "mal" not in targets:
            targets.append("mal")

        results: dict[str, Any] = {
            "status": "success",
            "synced_trackers": [],
            "errors": {},
            "retryable_trackers": [],
            "tracker_error_codes": {},
            "retry_payloads": {},
        }

        watched_at_ts = watched_at or datetime.fromtimestamp(self._clock(), timezone.utc).isoformat()

        # 1. Trakt Sync History
        if (
            "trakt" in targets
            and self.eligibility.execution(media, "trakt", "history").eligible
            and trakt_client.is_authenticated()
        ):
            try:
                adapter = TraktDeliveryAdapter(trakt_client)
                history_payload = adapter.manual_history_payload(media, watched_at_ts)
                trakt_res = await self.eligibility.send(
                    media,
                    "trakt",
                    "history",
                    adapter.write_history(history_payload),
                )
                if isinstance(trakt_res, dict) and trakt_res.get("send_blocked") is True:
                    results.setdefault("skipped", {})["trakt"] = trakt_res
                elif isinstance(trakt_res, dict) and trakt_res.get("error"):
                    results["errors"]["trakt"] = trakt_res["error"]
                    normalized = normalize_result(trakt_res)
                    if normalized.retryable:
                        results["retryable_trackers"].append("trakt")
                        results["tracker_error_codes"]["trakt"] = normalized.status_code
                        results["retry_payloads"]["trakt"] = history_payload
                else:
                    results["synced_trackers"].append("trakt")
            except Exception as e:
                results["errors"]["trakt"] = str(e)
                if normalize_result({"error": str(e)}).retryable:
                    results["retryable_trackers"].append("trakt")
                    results["retry_payloads"]["trakt"] = history_payload
                if not media._incognito_override_confirmed:
                    self.task_factory(self.notifier.send_failure_alert(media, "Trakt", str(e), user=media.username))

        # 2. Simkl Sync History
        if (
            "simkl" in targets
            and self.eligibility.execution(media, "simkl", "history").eligible
            and self.simkl_client.is_enabled()
            and self.simkl_client.is_authenticated()
        ):
            try:
                simkl_res = await self.eligibility.send(
                    media,
                    "simkl",
                    "history",
                    SimklDeliveryAdapter(self.simkl_client).write_history(media, watched_at_ts),
                )
                if isinstance(simkl_res, dict) and simkl_res.get("send_blocked") is True:
                    results.setdefault("skipped", {})["simkl"] = simkl_res
                elif isinstance(simkl_res, dict) and simkl_res.get("status") == "error":
                    results["errors"]["simkl"] = simkl_res.get("error", "Simkl sync error")
                    normalized = normalize_result(simkl_res)
                    if normalized.retryable:
                        results["retryable_trackers"].append("simkl")
                        results["tracker_error_codes"]["simkl"] = normalized.status_code
                else:
                    results["synced_trackers"].append("simkl")
            except Exception as e:
                results["errors"]["simkl"] = str(e)
                if normalize_result({"error": str(e)}).retryable:
                    results["retryable_trackers"].append("simkl")
                if not media._incognito_override_confirmed:
                    self.task_factory(self.notifier.send_failure_alert(media, "Simkl", str(e), user=media.username))

        # 3. TMDb (Watchlist / History)
        if "tmdb" in targets and self.tmdb_client.is_configured() and media.ids.get("tmdb"):
            tmdb_decision = self.eligibility.viewing_triggered(media, "tmdb", "watchlist")
            if not tmdb_decision.eligible:
                results.setdefault("skipped", {})["tmdb"] = {"status": "skipped", "reason": tmdb_decision.reason}
            else:
                try:
                    tmdb_res = await self.eligibility.send_viewing_triggered(
                        media,
                        "tmdb",
                        "watchlist",
                        self.tmdb_client.sync_watchlist(
                            media_type=media.media_type,
                            tmdb_id=media.ids["tmdb"],
                            watchlist=True,
                        ),
                    )
                    if isinstance(tmdb_res, dict) and tmdb_res.get("send_blocked") is True:
                        results.setdefault("skipped", {})["tmdb"] = tmdb_res
                    elif isinstance(tmdb_res, dict) and tmdb_res.get("status") == "error":
                        results["errors"]["tmdb"] = tmdb_res.get("error", "TMDb sync error")
                    else:
                        results["synced_trackers"].append("tmdb")
                except Exception as e:
                    results["errors"]["tmdb"] = str(e)

        # 4. Letterboxd Diary (Movies Only)
        if (
            media.media_type == "movie"
            and "letterboxd" in targets
            and self.eligibility.execution(media, "letterboxd", "history").eligible
        ):
            try:
                lb_res = await self.letterboxd_client.log_movie_entry(
                    title=media.title,
                    year=media.year,
                    rating=media.rating,
                    imdb_id=media.ids.get("imdb"),
                    tmdb_id=media.ids.get("tmdb"),
                    eligibility_media=media,
                    source_service="dashboard" if media.event == "manual.scrobble" else None,
                )
                if isinstance(lb_res, dict) and lb_res.get("status") == "error":
                    results["errors"]["letterboxd"] = lb_res.get("error", "Letterboxd error")
                else:
                    results["synced_trackers"].append("letterboxd")
            except Exception as e:
                results["errors"]["letterboxd"] = str(e)

        # 5. Serializd (TV Shows & Episodes Only)
        if (
            media.media_type in ("episode", "show")
            and "serializd" in targets
            and self.eligibility.execution(media, "serializd", "history").eligible
            and self.serializd_client.is_configured()
        ):
            try:
                ser_res = await self.eligibility.send(
                    media,
                    "serializd",
                    "history",
                    self.serializd_client.log_episode(
                        show_title=media.show_title or media.title,
                        season=media.season or 1,
                        episode=media.episode or 1,
                        tmdb_id=media.ids.get("tmdb"),
                        rating=media.rating,
                    ),
                )
                if isinstance(ser_res, dict) and ser_res.get("send_blocked") is True:
                    results.setdefault("skipped", {})["serializd"] = ser_res
                elif isinstance(ser_res, dict) and ser_res.get("status") == "error":
                    results["errors"]["serializd"] = ser_res.get("error", "Serializd error")
                else:
                    results["synced_trackers"].append("serializd")
            except Exception as e:
                results["errors"]["serializd"] = str(e)

        # 6. MDBList (Watchlist Ingestion)
        if "mdblist" in targets and self.mdblist_client.is_configured() and (
            media.ids.get("imdb") or media.ids.get("tmdb")
        ):
            mdb_decision = self.eligibility.viewing_triggered(media, "mdblist", "watchlist")
            if not mdb_decision.eligible:
                results.setdefault("skipped", {})["mdblist"] = {"status": "skipped", "reason": mdb_decision.reason}
            else:
                try:
                    mdb_res = await self.eligibility.send_viewing_triggered(
                        media,
                        "mdblist",
                        "watchlist",
                        self.mdblist_client.add_to_watchlist(
                            media_type=media.media_type,
                            imdb_id=media.ids.get("imdb"),
                            tmdb_id=media.ids.get("tmdb"),
                        ),
                    )
                    if isinstance(mdb_res, dict) and mdb_res.get("send_blocked") is True:
                        results.setdefault("skipped", {})["mdblist"] = mdb_res
                    elif isinstance(mdb_res, dict) and mdb_res.get("status") == "error":
                        results["errors"]["mdblist"] = mdb_res.get("error", "MDBList error")
                    else:
                        results["synced_trackers"].append("mdblist")
                except Exception as e:
                    results["errors"]["mdblist"] = str(e)

        # 7. Anime Trackers (AniList, MyAnimeList, Kitsu)
        try:
            anime_viewing = self.eligibility.live_viewing(media)
            if not anime_viewing.eligible:
                for tracker_key in ("anilist", "mal", "kitsu"):
                    if tracker_key in targets or (tracker_key == "mal" and "myanimelist" in targets):
                        results.setdefault("skipped", {})[tracker_key] = {
                            "status": "skipped",
                            "reason": anime_viewing.reason,
                        }
                resolved = None
            else:
                resolved = await self.anime_resolver.resolve(media)
            if resolved and resolved.get("is_anime"):
                # AniList
                if (
                    "anilist" in targets
                    and self.eligibility.execution(media, "anilist", "progress").eligible
                    and self.anilist_client.is_enabled()
                    and self.anilist_client.is_authenticated()
                ):
                    try:
                        ani_res = await self.eligibility.send_anime_progress(
                            media,
                            "anilist",
                            resolved,
                            lambda: self.anilist_client.update_progress(
                                media_id=resolved["anilist_id"],
                                episode=resolved.get("episode_number") or media.episode or 1,
                                total_episodes=resolved.get("episodes"),
                            ),
                        )
                        if isinstance(ani_res, dict) and ani_res.get("send_blocked") is True:
                            results.setdefault("skipped", {})["anilist"] = ani_res
                        elif isinstance(ani_res, dict) and ani_res.get("status") == "error":
                            results["errors"]["anilist"] = str(ani_res.get("errors", "AniList error"))
                        else:
                            results["synced_trackers"].append("anilist")
                    except Exception as e:
                        results["errors"]["anilist"] = str(e)

                # MyAnimeList
                if (
                    ("mal" in targets or "myanimelist" in targets)
                    and self.eligibility.execution(media, "mal", "progress").eligible
                    and self.mal_client.is_enabled()
                    and self.mal_client.is_authenticated()
                    and resolved.get("mal_id")
                ):
                    try:
                        mal_res = await self.eligibility.send_anime_progress(
                            media,
                            "mal",
                            resolved,
                            lambda: self.mal_client.update_progress(
                                anime_id=resolved["mal_id"],
                                episode=resolved.get("episode_number") or media.episode or 1,
                                total_episodes=resolved.get("episodes"),
                            ),
                        )
                        if isinstance(mal_res, dict) and mal_res.get("send_blocked") is True:
                            results.setdefault("skipped", {})["myanimelist"] = mal_res
                        elif isinstance(mal_res, dict) and mal_res.get("status") == "error":
                            results["errors"]["myanimelist"] = str(mal_res.get("error", "MAL error"))
                        else:
                            results["synced_trackers"].append("myanimelist")
                    except Exception as e:
                        results["errors"]["myanimelist"] = str(e)

                # Kitsu
                if (
                    "kitsu" in targets
                    and self.eligibility.execution(media, "kitsu", "progress").eligible
                    and self.kitsu_client.is_configured()
                    and resolved.get("kitsu_id")
                ):
                    try:
                        kit_res = await self.eligibility.send_anime_progress(
                            media,
                            "kitsu",
                            resolved,
                            lambda: self.kitsu_client.update_progress(
                                anime_id=resolved["kitsu_id"],
                                episode_number=resolved.get("episode_number") or media.episode or 1,
                                total_episodes=resolved.get("episodes"),
                            ),
                        )
                        if isinstance(kit_res, dict) and kit_res.get("send_blocked") is True:
                            results.setdefault("skipped", {})["kitsu"] = kit_res
                        elif isinstance(kit_res, dict) and kit_res.get("status") == "error":
                            results["errors"]["kitsu"] = str(kit_res.get("error", "Kitsu error"))
                        else:
                            results["synced_trackers"].append("kitsu")
                    except Exception as e:
                        results["errors"]["kitsu"] = str(e)
        except Exception as e:
            logger.warning("Anime resolution exception during manual scrobble: %s", e)

        if not results["synced_trackers"] and results["errors"]:
            results["status"] = "error"
        elif not results["synced_trackers"] and results.get("skipped"):
            results["status"] = "skipped"

        return results

    async def dispatch_rating(
        self,
        media: ParsedMedia,
        trakt_client: TraktClient,
        rating: int,
        selected_trackers: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        """Dispatch a user rating across all active and supported cloud trackers."""

        media_decision = self.eligibility.media(media)
        if not media_decision.eligible:
            return {"status": "skipped", "reason": media_decision.reason, "trackers": [], "skipped": {}}
        all_target_keys = ["trakt", "simkl", "tmdb", "anilist", "mal", "kitsu", "letterboxd", "serializd", "mdblist"]
        targets = [t.lower() for t in (selected_trackers if selected_trackers is not None else all_target_keys)]
        if "myanimelist" in targets and "mal" not in targets:
            targets.append("mal")

        results: dict[str, Any] = {
            "action": "rate",
            "rating": rating,
            "trackers": [],
            "trakt": None,
            "simkl": None,
            "tmdb": None,
            "anilist": None,
            "myanimelist": None,
            "kitsu": None,
            "letterboxd": None,
            "serializd": None,
            "is_anime": False,
            "skipped": {},
        }

        for target in targets:
            reason = self.capability_skip_reason(target, "ratings", media.media_type)
            if reason:
                results["skipped"]["mal" if target == "myanimelist" else target] = {
                    "status": "skipped",
                    "reason": reason,
                }

        # 1. Trakt Rating
        if (
            "trakt" in targets
            and self._write_allowed(media, "trakt", "ratings", results["skipped"])
            and trakt_client.is_authenticated()
        ):
            results["trackers"].append("trakt")
            try:
                trakt_res = await self.eligibility.send(
                    media,
                    "trakt",
                    "ratings",
                    TraktDeliveryAdapter(trakt_client).rate(media, rating),
                )
                results["trakt"] = trakt_res
            except Exception as e:
                logger.error("Trakt rating dispatch failed: %s", e)
                results["trakt"] = {"status": "error", "error": str(e)}

        # 2. Simkl Rating
        if (
            "simkl" in targets
            and self._write_allowed(media, "simkl", "ratings", results["skipped"])
            and self.simkl_client.is_enabled()
            and self.simkl_client.is_authenticated()
        ):
            results["trackers"].append("simkl")
            try:
                simkl_res = await self.eligibility.send(
                    media,
                    "simkl",
                    "ratings",
                    SimklDeliveryAdapter(self.simkl_client).rate(media, rating),
                )
                results["simkl"] = simkl_res
            except Exception as e:
                logger.error("Simkl rating dispatch failed: %s", e)
                results["simkl"] = {"status": "error", "error": str(e)}

        # 3. TMDb Rating
        if (
            "tmdb" in targets
            and self._write_allowed(media, "tmdb", "ratings", results["skipped"])
            and self.tmdb_client.is_configured()
            and media.ids.get("tmdb")
        ):
            results["trackers"].append("tmdb")
            try:
                tmdb_res = await self.tmdb_client.sync_rating(
                    media_type=media.media_type,
                    tmdb_id=media.ids["tmdb"],
                    rating=rating,
                )
                results["tmdb"] = tmdb_res
            except Exception as e:
                logger.error("TMDb rating dispatch failed: %s", e)
                results["tmdb"] = {"status": "error", "error": str(e)}

        # 4. Letterboxd Rating (Movies Only — also writes a dated diary entry)
        if media.media_type == "movie" and "letterboxd" in targets:
            lb_decision = self.eligibility.viewing_write_for_rating(media, "letterboxd")
            if not lb_decision.eligible:
                results["skipped"]["letterboxd"] = {"status": "skipped", "reason": lb_decision.reason}
            else:
                results["trackers"].append("letterboxd")
                try:
                    lb_res = await self.letterboxd_client.log_movie_entry(
                        title=media.title,
                        year=media.year,
                        rating=rating,
                        imdb_id=media.ids.get("imdb"),
                        tmdb_id=media.ids.get("tmdb"),
                        eligibility_media=media,
                    )
                    results["letterboxd"] = lb_res
                except Exception as e:
                    logger.error("Letterboxd rating dispatch failed: %s", e)
                    results["letterboxd"] = {"status": "error", "error": str(e)}

        # 5. Serializd Rating (Shows & Episodes Only — POSTs to /diary/log)
        if media.media_type in ("episode", "show") and "serializd" in targets and self.serializd_client.is_configured():
            ser_decision = self.eligibility.viewing_write_for_rating(media, "serializd")
            if not ser_decision.eligible:
                results["skipped"]["serializd"] = {"status": "skipped", "reason": ser_decision.reason}
            else:
                results["trackers"].append("serializd")
                try:
                    ser_res = await self.eligibility.send_viewing_rating(
                        media,
                        "serializd",
                        self.serializd_client.sync_rating(
                            show_title=media.show_title or media.title,
                            rating=rating,
                            season=media.season,
                            episode=media.episode,
                            tmdb_id=media.ids.get("tmdb"),
                        ),
                    )
                    if isinstance(ser_res, dict) and ser_res.get("send_blocked") is True:
                        results["trackers"].remove("serializd")
                        results["skipped"]["serializd"] = ser_res
                    results["serializd"] = ser_res
                except Exception as e:
                    logger.error("Serializd rating dispatch failed: %s", e)
                    results["serializd"] = {"status": "error", "error": str(e)}

        # 6. Anime Rating Dispatch (AniList, MyAnimeList, Kitsu)
        try:
            resolved_anime = await self.anime_resolver.resolve(media)
            if resolved_anime and resolved_anime.get("is_anime"):
                results["is_anime"] = True
                results["anime_info"] = resolved_anime

                # AniList Rating
                if (
                    "anilist" in targets
                    and self._write_allowed(media, "anilist", "ratings", results["skipped"])
                    and self.anilist_client.is_enabled()
                    and self.anilist_client.is_authenticated()
                ):
                    results["trackers"].append("anilist")
                    try:
                        ani_res = await self.anilist_client.update_rating(
                            media_id=resolved_anime["anilist_id"],
                            rating=float(rating),
                        )
                        results["anilist"] = ani_res
                    except Exception as e:
                        logger.error("AniList rating dispatch failed: %s", e)
                        results["anilist"] = {"status": "error", "error": str(e)}

                # MyAnimeList Rating
                if (
                    ("mal" in targets or "myanimelist" in targets)
                    and self._write_allowed(media, "mal", "ratings", results["skipped"])
                    and self.mal_client.is_enabled()
                    and self.mal_client.is_authenticated()
                    and resolved_anime.get("mal_id")
                ):
                    results["trackers"].append("myanimelist")
                    try:
                        mal_res = await self.mal_client.update_rating(
                            anime_id=resolved_anime["mal_id"],
                            rating=rating,
                        )
                        results["myanimelist"] = mal_res
                    except Exception as e:
                        logger.error("MAL rating dispatch failed: %s", e)
                        results["myanimelist"] = {"status": "error", "error": str(e)}

                # Kitsu Rating
                if (
                    "kitsu" in targets
                    and self._write_allowed(media, "kitsu", "ratings", results["skipped"])
                    and self.kitsu_client.is_configured()
                    and resolved_anime.get("kitsu_id")
                ):
                    results["trackers"].append("kitsu")
                    try:
                        kit_res = await self.kitsu_client.update_rating(
                            anime_id=resolved_anime["kitsu_id"],
                            rating=rating,
                        )
                        results["kitsu"] = kit_res
                    except Exception as e:
                        logger.error("Kitsu rating dispatch failed: %s", e)
                        results["kitsu"] = {"status": "error", "error": str(e)}
        except Exception as e:
            logger.error("Anime rating dispatch exception: %s", e)

        return results

    async def dispatch_unscrobble(
        self,
        media: ParsedMedia,
        trakt_client: TraktClient,
        selected_trackers: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        """Dispatch history removal across Trakt, Simkl, and anime trackers."""

        media_decision = self.eligibility.media(media)
        if not media_decision.eligible:
            return {"status": "skipped", "reason": media_decision.reason, "trackers": [], "skipped": {}}
        media = media.model_copy()
        media._explicit_viewing = True
        targets = [
            "mal" if t.lower() == "myanimelist" else t.lower()
            for t in (
                selected_trackers if selected_trackers is not None else ["trakt", "simkl", "anilist", "mal", "kitsu"]
            )
        ]

        results: dict[str, Any] = {
            "action": "unscrobble",
            "media": f"{media.show_title or media.title} ({media.year or 'N/A'})",
            "removed_trackers": [],
            "errors": {},
        }

        # 1. Trakt Remove History
        if (
            "trakt" in targets
            and self.eligibility.execution(media, "trakt", "history").eligible
            and trakt_client.is_authenticated()
        ):
            try:
                res = await self.eligibility.send(
                    media,
                    "trakt",
                    "history",
                    TraktDeliveryAdapter(trakt_client).remove_history(media),
                )
                if isinstance(res, dict) and res.get("send_blocked") is True:
                    results.setdefault("skipped", {})["trakt"] = res
                elif isinstance(res, dict) and (res.get("status") == "error" or res.get("retry_blocked")):
                    results["errors"]["trakt"] = res.get("error", "Trakt remove error")
                else:
                    results["removed_trackers"].append("trakt")
            except Exception as e:
                results["errors"]["trakt"] = str(e)

        # 2. Simkl Remove History
        if (
            "simkl" in targets
            and self.eligibility.execution(media, "simkl", "history").eligible
            and self.simkl_client.is_enabled()
            and self.simkl_client.is_authenticated()
        ):
            try:
                sim_res = await self.eligibility.send(
                    media,
                    "simkl",
                    "history",
                    SimklDeliveryAdapter(self.simkl_client).remove_history(media),
                )
                if isinstance(sim_res, dict) and sim_res.get("send_blocked") is True:
                    results.setdefault("skipped", {})["simkl"] = sim_res
                elif isinstance(sim_res, dict) and (sim_res.get("status") == "error" or sim_res.get("retry_blocked")):
                    results["errors"]["simkl"] = sim_res.get("error", "Simkl remove error")
                else:
                    results["removed_trackers"].append("simkl")
            except Exception as e:
                results["errors"]["simkl"] = str(e)

        # 3. Anime Remove Progress (AniList, MAL, Kitsu)
        try:
            resolved = await self.anime_resolver.resolve(media)
            if resolved and resolved.get("is_anime"):
                if (
                    "anilist" in targets
                    and self.eligibility.execution(media, "anilist", "progress").eligible
                    and self.anilist_client.is_enabled()
                    and self.anilist_client.is_authenticated()
                ):
                    try:
                        ani_res = await self.anilist_client.delete_progress(resolved["anilist_id"])
                        if isinstance(ani_res, dict) and ani_res.get("status") == "error":
                            results["errors"]["anilist"] = str(ani_res.get("errors", "AniList delete error"))
                        else:
                            results["removed_trackers"].append("anilist")
                    except Exception as e:
                        results["errors"]["anilist"] = str(e)

                if (
                    ("mal" in targets or "myanimelist" in targets)
                    and self.eligibility.execution(media, "mal", "progress").eligible
                    and self.mal_client.is_enabled()
                    and self.mal_client.is_authenticated()
                    and resolved.get("mal_id")
                ):
                    try:
                        mal_res = await self.mal_client.delete_progress(resolved["mal_id"])
                        if isinstance(mal_res, dict) and mal_res.get("status") == "error":
                            results["errors"]["mal"] = str(mal_res.get("error", "MAL delete error"))
                        else:
                            results["removed_trackers"].append("myanimelist")
                    except Exception as e:
                        results["errors"]["mal"] = str(e)

                if (
                    "kitsu" in targets
                    and self.eligibility.execution(media, "kitsu", "progress").eligible
                    and self.kitsu_client.is_configured()
                    and resolved.get("kitsu_id")
                ):
                    try:
                        kit_res = await self.kitsu_client.delete_progress(resolved["kitsu_id"])
                        if isinstance(kit_res, dict) and kit_res.get("status") == "error":
                            results["errors"]["kitsu"] = str(kit_res.get("error", "Kitsu delete error"))
                        else:
                            results["removed_trackers"].append("kitsu")
                    except Exception as e:
                        results["errors"]["kitsu"] = str(e)
        except Exception as e:
            logger.warning("Anime resolution exception during unscrobble: %s", e)

        return results

    async def get_status(self) -> dict[str, Any]:
        """Return connectivity, authentication, and categorization diagnostics for all trackers."""
        simkl_status = await self.simkl_client.check_connection()
        anilist_status = await self.anilist_client.check_connection()
        mal_status = await self.mal_client.check_connection()
        kitsu_status = await self.kitsu_client.check_connection()
        tmdb_status = await self.tmdb_client.check_connection()
        lb_status = await self.letterboxd_client.check_connection()
        ser_status = await self.serializd_client.check_connection()
        mdb_status = await self.mdblist_client.check_connection()

        active = []
        if self.settings.is_tracker_enabled("trakt"):
            active.append("trakt")
        if (
            self.settings.is_tracker_enabled("simkl")
            and simkl_status.get("authenticated")
            and simkl_status.get("enabled")
        ):
            active.append("simkl")
        if self.settings.is_tracker_enabled("tmdb") and tmdb_status.get("configured") and tmdb_status.get("enabled"):
            active.append("tmdb")
        if (
            self.settings.is_tracker_enabled("anilist")
            and anilist_status.get("authenticated")
            and anilist_status.get("enabled")
        ):
            active.append("anilist")
        if self.settings.is_tracker_enabled("mal") and mal_status.get("authenticated") and mal_status.get("enabled"):
            active.append("myanimelist")
        if (
            self.settings.is_tracker_enabled("kitsu")
            and kitsu_status.get("authenticated")
            and kitsu_status.get("enabled")
        ):
            active.append("kitsu")
        if self.settings.is_tracker_enabled("letterboxd") and lb_status.get("configured"):
            active.append("letterboxd")
        if (
            self.settings.is_tracker_enabled("serializd")
            and ser_status.get("authenticated")
            and ser_status.get("enabled")
        ):
            active.append("serializd")
        if self.settings.is_tracker_enabled("mdblist") and mdb_status.get("configured") and mdb_status.get("enabled"):
            active.append("mdblist")

        trakt_cid = getattr(self.config, "TRAKT_CLIENT_ID", "")
        if not trakt_cid:
            try:
                trakt_cid = self.settings.get_tracker_credentials("trakt", mask=False).get("client_id", "")
            except Exception:
                pass

        trackers_dict = {
            "trakt": {
                **TRACKER_REGISTRY["trakt"],
                "configured": bool(trakt_cid),
                "authenticated": bool(trakt_cid),
                "enabled": self.settings.is_tracker_enabled("trakt"),
            },
            "simkl": {
                **TRACKER_REGISTRY["simkl"],
                **simkl_status,
                "enabled": self.settings.is_tracker_enabled("simkl") and simkl_status.get("enabled", True),
            },
            "tmdb": {
                **TRACKER_REGISTRY["tmdb"],
                **tmdb_status,
                "enabled": self.settings.is_tracker_enabled("tmdb"),
            },
            "anilist": {
                **TRACKER_REGISTRY["anilist"],
                **anilist_status,
                "enabled": self.settings.is_tracker_enabled("anilist") and anilist_status.get("enabled", True),
            },
            "myanimelist": {
                **TRACKER_REGISTRY["myanimelist"],
                **mal_status,
                "enabled": self.settings.is_tracker_enabled("mal") and mal_status.get("enabled", True),
            },
            "kitsu": {
                **TRACKER_REGISTRY["kitsu"],
                **kitsu_status,
                "enabled": self.settings.is_tracker_enabled("kitsu"),
            },
            "letterboxd": {
                **TRACKER_REGISTRY["letterboxd"],
                **lb_status,
                "enabled": self.settings.is_tracker_enabled("letterboxd"),
            },
            "serializd": {
                **TRACKER_REGISTRY["serializd"],
                **ser_status,
                "enabled": self.settings.is_tracker_enabled("serializd"),
            },
            "mdblist": {
                **TRACKER_REGISTRY["mdblist"],
                **mdb_status,
                "enabled": self.settings.is_tracker_enabled("mdblist"),
            },
        }

        categories = {
            "universal": ["trakt", "simkl", "tmdb"],
            "anime": ["anilist", "myanimelist", "kitsu"],
            "social_diary": ["letterboxd", "serializd"],
            "lists_ratings": ["mdblist"],
        }

        return {
            "categories": categories,
            "active_trackers": active,
            "trackers": trackers_dict,
            # Backwards compatibility top-level tracker keys
            "trakt": trackers_dict["trakt"],
            "simkl": trackers_dict["simkl"],
            "tmdb": trackers_dict["tmdb"],
            "anilist": trackers_dict["anilist"],
            "myanimelist": trackers_dict["myanimelist"],
            "kitsu": trackers_dict["kitsu"],
            "letterboxd": trackers_dict["letterboxd"],
            "serializd": trackers_dict["serializd"],
            "mdblist": trackers_dict["mdblist"],
        }

    async def close(self) -> None:
        """Close underlying client sessions."""
        await self.simkl_client.close()
        await self.anilist_client.close()
        await self.mal_client.close()
        await self.kitsu_client.close()
        await self.tmdb_client.close()
        await self.letterboxd_client.close()
        await self.serializd_client.close()
        await self.mdblist_client.close()
