"""Comparison keys for media records and source-scoped playback references."""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Generic, TypeVar

from app.operations import EndpointReference, PlaybackSessionReference

CATALOG_PROVIDERS = ("imdb", "tmdb", "tvdb", "trakt", "simkl")
_RELEASE_SUFFIX = re.compile(r"\s+(?:\(([0-9]{4})\)|\[([0-9]{4})\])$")
_RELEASE_QUALITY_TOKEN = re.compile(
    r"^(?:480p|576p|720p|1080i|1080p|2160p|4k|uhd|hdr10\+?|hdr|dv|dovi|sdr)$",
    re.IGNORECASE,
)
_RELEASE_SOURCE_TOKEN = re.compile(
    r"^(?:bluray|blu-ray|bdrip|brrip|remux|web-dl|webdl|webrip|hdrip|dvdrip|hdtv|pdtv|repack)$",
    re.IGNORECASE,
)
_RELEASE_AMBIGUOUS_TOKEN = re.compile(
    r"^(?:web|proper|internal|extended|unrated|directors?\.?cut)$",
    re.IGNORECASE,
)
_RELEASE_CODEC_TOKEN = re.compile(
    r"^(?:x264|x265|h\.?264|h\.?265|hevc|av1|xvid|divx|10bit|8bit|aac\d*(?:\.\d+)?|ac3|eac3|ddp?\d*(?:\.\d+)?|dts(?:-hd)?|truehd|atmos|flac|mp3)$",
    re.IGNORECASE,
)
_RELEASE_YEAR_TOKEN = re.compile(r"^(?:19[0-9]{2}|20[0-9]{2}|2100)$")
_RELEASE_GROUP_SUFFIX = re.compile(r"-[A-Za-z0-9]{2,16}$")
T = TypeVar("T")
Key = tuple[object, ...]


def identifier(value: object) -> str | None:
    if isinstance(value, (str, int)) and not isinstance(value, bool):
        return str(value).strip() or None
    return None


def normalize_plex_uuid(value: object) -> str | None:
    """Normalize Plex server or player UUIDs for case-insensitive comparison."""
    token = identifier(value)
    return token.casefold() if token is not None else None


def normalize_plex_rating_key(value: object) -> str | None:
    """Normalize Plex ratingKey values such as '/library/metadata/12345' to '12345'."""
    token = identifier(value)
    if token is None:
        return None
    prefix = "/library/metadata/"
    if token.casefold().startswith(prefix):
        token = token[len(prefix) :]
    normalized = token.strip().strip("/")
    return normalized or None


def normalize_plex_account_id(value: object) -> str | None:
    """Normalize Plex account identifiers to trimmed strings."""
    return identifier(value)


def provider_identifier(provider: str, value: object) -> str | None:
    result = identifier(value)
    return result.lower() if provider == "imdb" and result else result


def positive_number(value: object, *, minimum: int = 1) -> int | None:
    token = identifier(value)
    if token and token.isascii() and token.isdecimal() and len(token) <= 9:
        number = int(token)
        if number >= minimum:
            return number
    return None


def episode_numbers(season: object, episode: object) -> tuple[int, int] | None:
    season_number = positive_number(season, minimum=0)
    episode_number = positive_number(episode)
    if season_number is None or episode_number is None:
        return None
    return season_number, episode_number


def title_key(title: object) -> str:
    return " ".join(title.casefold().split()) if isinstance(title, str) else ""


def split_release_year(title: str, year: object = None) -> tuple[str, int | None]:
    """Strip a trailing release year when it agrees with explicit metadata."""
    title = title.strip()
    explicit = positive_number(year, minimum=1000)
    suffix = _RELEASE_SUFFIX.search(title)
    if suffix:
        embedded = int(suffix[1] or suffix[2])
        if explicit is None or explicit == embedded:
            return title[: suffix.start()], explicit or embedded
    return title, explicit


def _is_technical_release_tag(token: str) -> bool:
    return bool(
        _RELEASE_QUALITY_TOKEN.match(token) or _RELEASE_SOURCE_TOKEN.match(token) or _RELEASE_CODEC_TOKEN.match(token)
    )


def _is_release_tag(token: str) -> bool:
    return _is_technical_release_tag(token) or bool(_RELEASE_AMBIGUOUS_TOKEN.match(token))


def normalize_release_title(raw_title: str, explicit_year: int | None = None) -> tuple[str, int | None, bool]:
    """Conservatively derive a lookup title/year from a release-style filename title.

    Returns ``(candidate_title, candidate_year, normalized)``. Normal movie or
    show titles (including titles with punctuation, embedded numbers/years like
    ``Blade Runner 2049`` or ``2001: A Space Odyssey``, remakes, foreign titles,
    and titles containing English words like ``Web`` or ``Proper``) are returned
    unchanged with ``normalized=False``.
    """
    title = (raw_title or "").strip()
    if not title:
        return "", explicit_year, False

    # Require dot/underscore-separated tokens OR an unambiguous technical release tag
    # (never treat bare English words like "web" or "proper" as standalone release markers).
    has_sep = "." in title or "_" in title
    if not has_sep and not any(_is_technical_release_tag(tok) for tok in re.split(r"[\s]+", title)):
        return title, explicit_year, False

    # Strip a trailing release group token (e.g. "-RARBG") only when release tags appear.
    stripped = _RELEASE_GROUP_SUFFIX.sub("", title) if has_sep else title
    raw_tokens = [tok for tok in re.split(r"[._\s]+", stripped) if tok]
    if len(raw_tokens) < 3:
        return title, explicit_year, False

    tech_indices = [idx for idx, tok in enumerate(raw_tokens) if _is_technical_release_tag(tok)]
    if not tech_indices:
        return title, explicit_year, False
    tag_indices = [idx for idx, tok in enumerate(raw_tokens) if _is_release_tag(tok)]
    first_tag_idx = tag_indices[0] if tag_indices[0] <= tech_indices[0] else tech_indices[0]
    prefix_tokens = raw_tokens[:first_tag_idx]
    if not prefix_tokens:
        return title, explicit_year, False

    candidate_year = explicit_year
    # Only extract a trailing year token right before the release tags if it is
    # not the sole token (preserves numeric titles like "1917.1080p.BluRay").
    if len(prefix_tokens) >= 2 and _RELEASE_YEAR_TOKEN.match(prefix_tokens[-1]):
        parsed_year = int(prefix_tokens[-1])
        if explicit_year is None or explicit_year == parsed_year:
            candidate_year = parsed_year
            prefix_tokens = prefix_tokens[:-1]

    candidate_title = " ".join(prefix_tokens).strip()
    if not candidate_title or candidate_title == title:
        return title, explicit_year, False
    return candidate_title, candidate_year, True


def mapping(value: object) -> Mapping[str, object]:
    return value if isinstance(value, Mapping) else {}


@dataclass(frozen=True)
class MatchIdentity:
    kind: str
    ids: dict[str, str] = field(repr=False)
    title: str = field(repr=False)
    year: int | None
    coordinates: tuple[int, int] | None = None

    @property
    def usable(self) -> bool:
        return (self.kind != "episode" or self.coordinates is not None) and (
            bool(self.ids) or bool(self.title and self.year)
        )

    def provider_keys(self) -> list[Key]:
        return [(self.kind, self.coordinates, provider, value) for provider, value in self.ids.items()]

    def name_key(self) -> Key:
        return (self.kind, self.coordinates, self.title)


def match_identity(
    kind: str,
    ids: object,
    title: object,
    year: object,
    coordinates: tuple[int, int] | None = None,
    *,
    providers: tuple[str, ...] = CATALOG_PROVIDERS,
) -> MatchIdentity:
    raw = {str(key).strip().lower(): value for key, value in mapping(ids).items()}
    normalized = {
        provider: value for provider in providers if (value := provider_identifier(provider, raw.get(provider)))
    }
    clean_title, clean_year = split_release_year(title if isinstance(title, str) else "", year)
    return MatchIdentity(kind, normalized, title_key(clean_title), clean_year, coordinates)


def conflicting_ids(left: MatchIdentity, right: MatchIdentity) -> bool:
    return any(value != right.ids[provider] for provider, value in left.ids.items() if provider in right.ids)


@dataclass(frozen=True)
class Match(Generic[T]):
    value: T | None = field(default=None, repr=False)
    ambiguous: bool = False


class IdentityIndex(Generic[T]):
    """Exact provider keys win. Ambiguity is different from an absent counterpart."""

    def __init__(self) -> None:
        self._records: list[tuple[MatchIdentity, T]] = []
        self._providers: dict[Key, set[int]] = {}
        self._names: dict[Key, list[int]] = {}

    def add(self, identity: MatchIdentity, value: T) -> None:
        index = len(self._records)
        self._records.append((identity, value))
        for key in identity.provider_keys():
            self._providers.setdefault(key, set()).add(index)
        if identity.title:
            self._names.setdefault(identity.name_key(), []).append(index)

    def match(self, identity: MatchIdentity) -> Match[T]:
        if not identity.usable:
            return Match(ambiguous=True)
        possible: set[int] = set()
        for key in identity.provider_keys():
            possible.update(self._providers.get(key, ()))
        if not possible and identity.title:
            for index in self._names.get(identity.name_key(), ()):
                candidate = self._records[index][0]
                if identity.year is None or candidate.year is None:
                    # Equal names with missing release years cannot prove absence or equality.
                    return Match(ambiguous=True)
                if identity.year == candidate.year:
                    possible.add(index)
        if len(possible) != 1:
            return Match(ambiguous=bool(possible))
        candidate, value = self._records[possible.pop()]
        if conflicting_ids(identity, candidate):
            return Match(ambiguous=True)
        return Match(value=value)


@dataclass(frozen=True)
class PlaybackSource:
    reference: PlaybackSessionReference = field(repr=False)
    account_label: str = field(repr=False)
    device_id: str | None = field(default=None, repr=False)

    def key(self) -> tuple[str | None, ...]:
        source = self.reference.source
        # A device label is a local fallback slot, not an upstream session ID.
        device = self.device_id or self.reference.player or self.reference.device
        return (
            source.service,
            source.instance,
            source.account or self.account_label,
            "session" if self.reference.session_id else "device",
            self.reference.session_id or device,
        )


def playback_source(
    server: str, username: str, player: str | None, device: str | None, payload: object
) -> PlaybackSource:
    raw = mapping(payload)
    if server == "plex":
        instance = identifier(mapping(raw.get("Server")).get("uuid"))
        account = identifier(mapping(raw.get("Account")).get("id"))
        device_id = identifier(mapping(raw.get("Player")).get("uuid"))
        session_id = None  # The standard Plex webhook only identifies the player.
    else:
        instance = identifier(raw.get("ServerId") or mapping(raw.get("Server")).get("Id"))
        account = identifier(raw.get("UserId") or mapping(raw.get("User")).get("Id"))
        device_id = identifier(raw.get("DeviceId") or mapping(raw.get("Session")).get("DeviceId"))
        session_id = identifier(raw.get("PlaySessionId") or mapping(raw.get("PlaybackInfo")).get("PlaySessionId"))
    source = EndpointReference(server, account, instance)
    return PlaybackSource(
        PlaybackSessionReference(session_id, source, player, device, player_id=device_id), username, device_id
    )


def movie_identity(kind: str, record: Mapping[str, object]) -> MatchIdentity:
    return match_identity(kind, record.get("ids"), record.get("title"), record.get("year"))


def projected_media_identity(media: object) -> MatchIdentity:
    kind = getattr(media, "media_type", "movie")
    coordinates = episode_numbers(getattr(media, "season", None), getattr(media, "episode", None))
    if kind == "episode":
        return match_identity(
            kind,
            getattr(media, "ids", None),
            getattr(media, "show_title", None),
            getattr(media, "show_year", None),
            coordinates,
        )
    return match_identity(
        kind, getattr(media, "ids", None), getattr(media, "title", None), getattr(media, "year", None)
    )


def find_unique_media(media: object, candidates: list[dict[str, object]]) -> dict[str, object] | None:
    """Select a unique provider or title-and-year match for server writes."""
    target = projected_media_identity(media)
    index: IdentityIndex[dict[str, object]] = IdentityIndex()
    seen: set[str] = set()
    for item in candidates:
        if item.get("kind") != target.kind:
            continue
        native_id = identifier(item.get("rating_key"))
        if native_id is None or native_id in seen:
            continue
        seen.add(native_id)
        if target.kind == "episode":
            coords = episode_numbers(item.get("season"), item.get("episode"))
            if coords is None:
                continue
            identity = match_identity(
                "episode", item.get("ids"), item.get("series_title"), item.get("series_year"), coords
            )
        else:
            identity = movie_identity(target.kind, item)
        index.add(identity, {**item, "rating_key": native_id})
    return index.match(target).value


def echo_keys(server: str, native_id: object, ids: object) -> list[tuple[str, str]]:
    """Pair a cache key with the identifier used by the legacy echo response."""
    keys = []
    server = server.strip().lower()
    native = identifier(native_id)
    if native:
        keys.append((f"{server}:native:{native}", native))
    for provider, raw in mapping(ids).items():
        provider = provider.strip().lower()
        if token := provider_identifier(provider, raw):
            keys.append((f"{server}:{provider}:{token}", token))
    return keys


def catalog_runtime_ms(minutes: object) -> int | None:
    """Convert a provider's positive integer catalog runtime to milliseconds."""
    return minutes * 60_000 if type(minutes) is int and minutes > 0 else None
