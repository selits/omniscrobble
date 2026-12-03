"""Private evidence for rechecking held automation events."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from app.media_identity import playback_source
from app.plex_parser import ParsedMedia
from app.services.eligibility import media_file_path

REVIEW_EVIDENCE_KEY = "review_evidence"
REVIEW_MEDIA_EXCLUDED_FIELDS = {"raw_payload", "file_path", "poster_url", "backdrop_url"}


class ReviewEvidence(BaseModel):
    """Minimal upstream identity and filter evidence from the original observation."""

    model_config = ConfigDict(strict=True)

    version: Literal[1]
    entrypoint: str
    service: str
    file_path: str | None = None
    account: str | None = None
    instance: str | None = None
    session_id: str | None = None
    device_id: str | None = None

    @classmethod
    def capture(cls, media: ParsedMedia, entrypoint: str) -> "ReviewEvidence":
        service = media.server_type
        if entrypoint in {"api_scrobble", "debug_replay_standalone", "debug_replay_player"}:
            service = "standalone"
        reported = playback_source(service, media.username, media.player, media.device, media.raw_payload)
        source = reported.reference.source
        return cls(
            version=1,
            entrypoint=entrypoint,
            service=service,
            file_path=media_file_path(media) or None,
            account=source.account,
            instance=source.instance,
            session_id=reported.reference.session_id,
            device_id=reported.device_id,
        )

    def apply(self, media: ParsedMedia) -> ParsedMedia:
        # Rebuild only the identifiers consumed by playback and queue projection.
        identity: dict[str, Any] = {}
        if self.service == "plex":
            if self.account:
                identity["Account"] = {"id": self.account}
            if self.instance:
                identity["Server"] = {"uuid": self.instance}
            if self.device_id:
                identity["Player"] = {"uuid": self.device_id}
        elif self.service in {"jellyfin", "emby"}:
            identity = {
                key: value
                for key, value in (
                    ("UserId", self.account),
                    ("ServerId", self.instance),
                    ("PlaySessionId", self.session_id),
                    ("DeviceId", self.device_id),
                )
                if value is not None
            }
        return media.model_copy(
            update={"server_type": self.service, "file_path": self.file_path, "raw_payload": identity}
        )
