"""Small Trakt/Simkl delivery adapters over clients selected by the caller.

These adapters own provider mapping only. They do not select accounts, decide
eligibility or completion, catch failures, retry, enqueue, notify, or own clients.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from math import isfinite
from typing import TYPE_CHECKING, Any, Literal

from app.plex_parser import ParsedMedia
from app.services.result_normalizer import trakt_history_result, trakt_rating_result

if TYPE_CHECKING:
    from app.clients.simkl_client import SimklClient
    from app.clients.trakt_client import TraktClient

PlaybackPhase = Literal["start", "pause", "stop"]


@dataclass(frozen=True)
class TraktDeliveryAdapter:
    client: TraktClient = field(repr=False)

    async def playback(self, phase: PlaybackPhase, media: ParsedMedia, progress: float) -> dict[str, Any]:
        if phase == "start":
            return await self.client.scrobble_start(media, progress=progress)
        if phase == "pause":
            return await self.client.scrobble_pause(media, progress=progress)
        return await self.client.scrobble_stop(media, progress=progress)

    @staticmethod
    def manual_history_payload(media: ParsedMedia, watched_at: str) -> dict[str, Any]:
        """Keep manual show/episode matching distinct from live direct-episode IDs."""
        if media.media_type == "episode":
            show: dict[str, Any] = {
                "title": media.show_title or media.title,
                "seasons": [
                    {
                        "number": media.season if media.season is not None else 1,
                        "episodes": [
                            {"number": media.episode if media.episode is not None else 1, "watched_at": watched_at}
                        ],
                    }
                ],
            }
            show_ids = media.show_ids if media.show_ids else (media.ids if media.ids_scope != "episode" else {})
            show_year = (
                media.show_year
                if media.show_year is not None
                else (media.year if not media.show_ids and media.ids_scope != "episode" else None)
            )
            if show_year:
                show["year"] = show_year
            if show_ids:
                show["ids"] = show_ids
            return {"shows": [show]}
        movie: dict[str, Any] = {"title": media.title, "watched_at": watched_at}
        if media.year:
            movie["year"] = media.year
        if media.ids:
            movie["ids"] = media.ids
        return {"movies": [movie]}

    async def write_history(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Deliver the exact Trakt history payload, including original timestamps."""
        return trakt_history_result(await self.client.sync_history(payload))

    async def rate(self, media: ParsedMedia, rating: int) -> dict[str, Any]:
        return trakt_rating_result(await self.client.sync_ratings(media.to_trakt_rating_payload(rating)))

    async def remove_history(self, media: ParsedMedia) -> dict[str, Any]:
        return await self.client.remove_history(media.to_trakt_history_payload())


@dataclass(frozen=True)
class SimklDeliveryAdapter:
    client: SimklClient = field(repr=False)

    async def playback(self, phase: PlaybackPhase, media: ParsedMedia, progress: float) -> dict[str, Any]:
        if phase == "start":
            return await self.client.scrobble_start(media, progress=progress)
        if phase == "pause":
            return await self.client.scrobble_pause(media, progress=progress)
        return await self.client.scrobble_stop(media, progress=progress)

    async def stop_uncompleted(self, media: ParsedMedia, progress: float) -> dict[str, Any]:
        """Save a stopped session without allowing the native stop to write history."""
        if not isfinite(progress):
            return {"status": "skipped", "reason": "Invalid playback progress."}
        if round(progress, 1) >= 100:
            return await self.client.scrobble_pause(media, progress=progress)
        return await self.client.scrobble_stop(media, progress=progress, min_progress=100)

    async def write_history(self, media: ParsedMedia, watched_at: str) -> dict[str, Any]:
        """Use Simkl's existing normalized-media mapping, separately from playback."""
        return await self.client.sync_history(media, watched_at=watched_at)

    async def rate(self, media: ParsedMedia, rating: int) -> dict[str, Any]:
        return await self.client.sync_ratings(media, rating=rating)

    @staticmethod
    def removal_payload(media: ParsedMedia) -> dict[str, Any]:
        """Preserve Simkl's show/season removal form without history timestamps."""
        if media.media_type == "movie":
            movie: dict[str, Any] = {"title": media.title}
            if media.year:
                movie["year"] = media.year
            if media.ids:
                movie["ids"] = media.ids
            return {"movies": [movie]}
        show: dict[str, Any] = {
            "title": media.show_title or media.title,
            "seasons": [
                {
                    "number": media.season if media.season is not None else 1,
                    "episodes": [{"number": media.episode if media.episode is not None else 1}],
                }
            ],
        }
        if media.year:
            show["year"] = media.year
        if media.ids:
            show["ids"] = media.ids
        return {"shows": [show]}

    async def remove_history(self, media: ParsedMedia) -> dict[str, Any]:
        return await self.client.remove_history(self.removal_payload(media))
