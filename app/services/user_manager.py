from __future__ import annotations

import logging
import os
import re
from collections.abc import Iterable
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

from app.clocks import Clock, Sleep, resolve_clock, resolve_sleep
from app.transports import TransportFactory

try:
    from app.clients.anilist_client import AniListClient
    from app.clients.mal_client import MyAnimeListClient
    from app.clients.simkl_client import SimklClient
    from app.clients.trakt_client import TraktClient
    from app.config import Config
except ImportError:
    from anilist_client import AniListClient
    from config import Config
    from mal_client import MyAnimeListClient
    from simkl_client import SimklClient
    from trakt_client import TraktClient

logger = logging.getLogger("user_manager")

PRIMARY_PROFILE_KEY = "__primary__"
RESERVED_PROFILE_NAMES = frozenset({"default", "__primary__", ".", ".."})
SUPPORTED_TRACKERS = frozenset({"trakt", "simkl", "anilist", "mal"})

# Retained solely for startup legacy token inventory & migration; never used at runtime.
_SAFE_FILENAME_RE = re.compile(r"[^a-z0-9_-]")
_VALID_NAMED_PROFILE_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_LEGACY_TOKEN_SUFFIXES: tuple[tuple[str, str], ...] = (
    ("_simkl_tokens", "simkl"),
    ("_anilist_tokens", "anilist"),
    ("_mal_tokens", "mal"),
    ("_tokens", "trakt"),
)
_TRACKER_SUFFIXES = tuple(f"_{tracker}" for tracker in ("simkl", "anilist", "mal"))


def normalize_tracker(tracker: str | None) -> str:
    """Validate and normalize a supported multi-user tracker identifier."""
    t_id = (tracker or "trakt").lower().strip()
    if t_id == "myanimelist":
        t_id = "mal"
    if t_id not in SUPPORTED_TRACKERS:
        raise ValueError(f"Unsupported multi-user tracker: {tracker}")
    return t_id


def named_profile_key(username: str | None) -> str:
    """Validate and normalize a non-primary named tracker profile without stripping punctuation."""
    raw = str(username or "").strip().lower()
    if not raw:
        raise ValueError("A named profile username is required.")
    if raw == "default":
        raise ValueError("The username 'default' is reserved for the primary profile.")
    if raw in RESERVED_PROFILE_NAMES or ".." in raw or raw.startswith(".") or raw.endswith("."):
        raise ValueError(f"Invalid profile username: {username!r}")
    if not _VALID_NAMED_PROFILE_RE.fullmatch(raw):
        raise ValueError(f"Invalid profile username: {username!r}")
    return raw


def is_valid_named_profile(username: str | None) -> bool:
    """Return True when username identifies a valid non-primary profile."""
    try:
        named_profile_key(username)
    except ValueError:
        return False
    return True


def named_token_filename(owner: str, tracker: str, *, tagged: bool = False) -> str:
    if tracker == "trakt" and not tagged and not owner.endswith(_TRACKER_SUFFIXES):
        return f"{owner}_tokens.json"
    return f"_{tracker}.{owner}_tokens.json"


def parse_token_filename(filename: str) -> tuple[str, str] | None:
    """Extract (owner_stem, tracker_id) from a per-user token JSON filename."""
    path = Path(filename)
    if path.name != filename or path.suffix != ".json":
        return None
    stem = path.stem
    if stem.startswith("_") and stem.endswith("_tokens"):
        tracker, _, owner = stem[1 : -len("_tokens")].partition(".")
        if tracker in SUPPORTED_TRACKERS and is_valid_named_profile(owner):
            return owner, tracker
    for suffix, tracker_id in _LEGACY_TOKEN_SUFFIXES:
        if stem.endswith(suffix):
            owner = stem[: -len(suffix)]
            if owner:
                return owner, tracker_id
            return None
    return None


class UserClientManager:
    """Manages multi-user client instances across Trakt, Simkl, AniList, and MAL."""

    def __init__(
        self,
        config: type[Config] = Config,
        default_client: Optional[TraktClient] = None,
        tokens_dir: Optional[Path] = None,
        *,
        primary_trackers: dict[str, SimklClient | AniListClient | MyAnimeListClient] | None = None,
        settings=None,
        crypto=None,
        clock: Clock | None = None,
        transport_factory: TransportFactory | None = None,
        sleep: Sleep | None = None,
    ):
        self._transport_factory = transport_factory
        self._sleep = resolve_sleep(sleep)
        self._clock = resolve_clock(clock)
        self.config = config
        self.settings = settings
        self.crypto = crypto
        self.tokens_dir = tokens_dir if tokens_dir is not None else (config.BASE_DIR / "data" / "tokens")
        self.tokens_dir.mkdir(parents=True, exist_ok=True)
        self._clients: dict[str, TraktClient] = {}
        self._tracker_clients: dict[tuple[str, str], Any] = {
            (PRIMARY_PROFILE_KEY, tracker): client for tracker, client in (primary_trackers or {}).items()
        }
        self._legacy_token_report: dict[str, Any] = {"migrated": [], "ambiguous": [], "canonical": []}
        self._ambiguous_trakt_owners: set[str] = set()

        if default_client:
            self.set_default_client(default_client)

    def set_default_client(self, client: TraktClient) -> None:
        """Register the primary default TraktClient instance."""
        self._clients[PRIMARY_PROFILE_KEY] = client
        self._tracker_clients[(PRIMARY_PROFILE_KEY, "trakt")] = client

    def update_credentials(self, client_id: Optional[str] = None, client_secret: Optional[str] = None) -> None:
        """Update the Trakt app credentials across registered Trakt clients."""
        for client in self._clients.values():
            client.update_credentials(client_id=client_id, client_secret=client_secret)

    def _resolve_namespace(self, username: Optional[str], *, allow_primary: bool = True) -> str:
        raw = str(username or "").strip().lower()
        if not raw or raw in {"default", PRIMARY_PROFILE_KEY}:
            if not allow_primary:
                raise ValueError("The primary tracker namespace cannot be resolved from a named profile.")
            return PRIMARY_PROFILE_KEY
        return named_profile_key(raw)

    def get_tokens_file(
        self, username: Optional[str] = None, tracker: str = "trakt", *, allow_primary: bool = True
    ) -> Path:
        """Resolve the token JSON file path for a given username and tracker."""
        t_id = normalize_tracker(tracker)
        ns = self._resolve_namespace(username, allow_primary=allow_primary)

        if ns == PRIMARY_PROFILE_KEY:
            if t_id == "simkl":
                return getattr(self.config, "SIMKL_TOKENS_FILE", self.config.BASE_DIR / "data" / "simkl_tokens.json")
            if t_id == "anilist":
                return getattr(self.config, "ANILIST_TOKENS_FILE", self.config.BASE_DIR / "data" / "anilist_token.json")
            if t_id == "mal":
                return getattr(self.config, "MAL_TOKENS_FILE", self.config.BASE_DIR / "data" / "mal_tokens.json")
            return self.config.TRAKT_TOKENS_FILE

        direct_file = self.tokens_dir / named_token_filename(ns, t_id)
        if t_id == "trakt":
            tagged_file = self.tokens_dir / named_token_filename(ns, t_id, tagged=True)
            if ns in self._ambiguous_trakt_owners or tagged_file.exists() or tagged_file.is_symlink():
                direct_file = tagged_file
        if direct_file.is_symlink():
            raise ValueError("Token path cannot be a symlink.")
        resolved_dir = self.tokens_dir.resolve()
        resolved_candidate = direct_file.resolve()
        if not resolved_candidate.is_relative_to(resolved_dir) or resolved_candidate.parent != resolved_dir:
            raise ValueError("Resolved token path escapes tokens directory.")
        return direct_file

    def get_client(self, username: Optional[str] = None, *, allow_primary: bool = True) -> TraktClient:
        """Return a cached or newly instantiated TraktClient for the user."""
        ns = self._resolve_namespace(username, allow_primary=allow_primary)
        if ns in self._clients:
            return self._clients[ns]

        token_file = self.get_tokens_file(
            None if ns == PRIMARY_PROFILE_KEY else ns, tracker="trakt", allow_primary=allow_primary
        )
        client = TraktClient(
            config=self.config,
            tokens_file=token_file,
            settings=self.settings,
            crypto=self.crypto,
            clock=self._clock,
            transport_factory=self._transport_factory,
            sleep=self._sleep,
        )
        self._clients[ns] = client
        self._tracker_clients[(ns, "trakt")] = client
        return client

    def get_tracker_client(
        self, username: Optional[str] = None, tracker: str = "trakt", *, allow_primary: bool = True
    ) -> Any:
        """Return a cached or newly instantiated client for the user and tracker."""
        t_id = normalize_tracker(tracker)
        ns = self._resolve_namespace(username, allow_primary=allow_primary)

        cache_key = (ns, t_id)
        if cache_key in self._tracker_clients:
            return self._tracker_clients[cache_key]

        token_file = self.get_tokens_file(
            None if ns == PRIMARY_PROFILE_KEY else ns, tracker=t_id, allow_primary=allow_primary
        )

        if t_id == "trakt":
            client = self.get_client(None if ns == PRIMARY_PROFILE_KEY else ns, allow_primary=allow_primary)
            self._tracker_clients[cache_key] = client
            return client
        if t_id == "simkl":
            client = SimklClient(
                config=self.config,
                tokens_file=token_file,
                settings=self.settings,
                crypto=self.crypto,
                clock=self._clock,
                transport_factory=self._transport_factory,
            )
        elif t_id == "anilist":
            client = AniListClient(
                config=self.config,
                tokens_file=token_file,
                settings=self.settings,
                crypto=self.crypto,
                transport_factory=self._transport_factory,
            )
        else:
            client = MyAnimeListClient(
                config=self.config,
                tokens_file=token_file,
                settings=self.settings,
                crypto=self.crypto,
                transport_factory=self._transport_factory,
            )

        self._tracker_clients[cache_key] = client
        return client

    def is_user_authenticated(self, username: Optional[str] = None, *, allow_primary: bool = True) -> bool:
        """Check if a specific user has valid authenticated Trakt credentials."""
        if not username:
            return False
        try:
            return self.get_client(username, allow_primary=allow_primary).is_authenticated()
        except ValueError:
            return False

    def is_tracker_authenticated(
        self, username: Optional[str] = None, tracker: str = "trakt", *, allow_primary: bool = True
    ) -> bool:
        """Check if a specific user has authenticated credentials for the given tracker."""
        if not username:
            return False
        try:
            client = self.get_tracker_client(username, tracker, allow_primary=allow_primary)
            return bool(client.is_authenticated())
        except Exception:
            return False

    def disconnect_user_tracker(self, username: Optional[str], tracker: str, *, allow_primary: bool = True) -> bool:
        """Purge token file and clear cache for a specific user and tracker."""
        t_id = normalize_tracker(tracker)
        ns = self._resolve_namespace(username, allow_primary=allow_primary)
        target_arg = None if ns == PRIMARY_PROFILE_KEY else ns
        token_file = self.get_tokens_file(target_arg, tracker=t_id, allow_primary=allow_primary)
        if ns != PRIMARY_PROFILE_KEY and token_file.is_symlink():
            raise ValueError("Refusing to remove symlinked token file.")

        cache_key = (ns, t_id)
        if ns == PRIMARY_PROFILE_KEY:
            client = self._tracker_clients.get(cache_key) or (self._clients.get(ns) if t_id == "trakt" else None)
            if client and hasattr(client, "delete_tokens"):
                existed = token_file.exists()
                client.delete_tokens()
                return existed
        else:
            client = self._tracker_clients.pop(cache_key, None)
            if t_id == "trakt":
                self._clients.pop(ns, None)
            if isinstance(client, SimklClient):
                client.account_generation += 1
            for attr in ("access_token", "refresh_token", "user_name", "_tokens"):
                if client and hasattr(client, attr):
                    setattr(client, attr, None)

        if token_file.exists():
            try:
                token_file.unlink()
                logger.info("Purged token file for user '%s', tracker '%s': %s", ns, t_id, token_file)
                return True
            except Exception as e:
                logger.error("Failed to remove token file %s: %s", token_file, e)
                return False
        return False

    def get_user_trackers_status(self, username: Optional[str] = None, *, allow_primary: bool = True) -> dict[str, Any]:
        """Returns connection and username info for all supported multi-user trackers."""
        ns = self._resolve_namespace(username, allow_primary=allow_primary)
        target_arg = None if ns == PRIMARY_PROFILE_KEY else ns
        res: dict[str, Any] = {}
        for t_id in ("trakt", "simkl", "anilist", "mal"):
            try:
                client = self.get_tracker_client(target_arg, t_id, allow_primary=allow_primary)
                auth = bool(client.is_authenticated())
                uname = getattr(client, "user_name", None)
                if not uname and auth and t_id == "trakt":
                    uname = getattr(client, "username", None)
                token_info_fn = getattr(client, "get_token_info", None)
                token_info = token_info_fn() if callable(token_info_fn) else {}
                if not isinstance(token_info, dict):
                    token_info = {}
                reauth_flag = getattr(client, "_reauth_required", False) is True
                auth_state = token_info.get("auth_state") or (
                    "reauth_required" if reauth_flag else ("authenticated" if auth else "unlinked")
                )
                needs_reauth = bool(
                    reauth_flag
                    or token_info.get("reauth_required")
                    or token_info.get("status") in {"expired", "reauth_required"}
                )
                res[t_id] = {
                    "authenticated": auth,
                    "username": uname or ("Connected" if auth else "Not Connected"),
                    "user": uname,
                    "tokens_file": str(self.get_tokens_file(target_arg, t_id, allow_primary=allow_primary).name),
                    "auth_state": auth_state,
                    "needs_reauth": needs_reauth,
                    "refreshable": bool(token_info.get("refreshable", False)),
                }
            except Exception as e:
                res[t_id] = {"authenticated": False, "username": None, "user": None, "error": str(e)}
        return res

    def _evict_cached_tracker(self, owner: str, tracker_id: str) -> None:
        self._tracker_clients.pop((owner, tracker_id), None)
        if tracker_id == "trakt":
            self._clients.pop(owner, None)

    @staticmethod
    def _move_file_exclusive(src: Path, dst: Path) -> None:
        try:
            os.link(src, dst)
        except FileExistsError as exc:
            raise FileExistsError(f"Target token file '{dst.name}' already exists.") from exc
        src.unlink()

    def inventory_legacy_token_files(
        self, known_usernames: Iterable[str] = (), *, filenames: Iterable[str] | None = None
    ) -> dict[str, list[dict[str, Any]]]:
        """Inventory per-user token files and classify unambiguous legacy filenames vs ambiguous ones."""
        known_owners: set[str] = set()
        for raw_name in known_usernames:
            if is_valid_named_profile(raw_name):
                known_owners.add(named_profile_key(raw_name))
        cowatch_user = getattr(self.config, "CO_WATCH_USER", "").strip()
        if is_valid_named_profile(cowatch_user):
            known_owners.add(named_profile_key(cowatch_user))

        dot_stripped: dict[str, set[str]] = {}
        for owner in known_owners:
            legacy_stem = _SAFE_FILENAME_RE.sub("", owner)
            if legacy_stem != owner:
                dot_stripped.setdefault(legacy_stem, set()).add(owner)

        migratable: list[dict[str, Any]] = []
        ambiguous: list[dict[str, Any]] = []
        canonical: list[dict[str, Any]] = []

        paths = self.tokens_dir.glob("*.json") if filenames is None else (self.tokens_dir / name for name in filenames)
        for path in sorted(paths):
            parsed = parse_token_filename(path.name)
            if parsed is None:
                continue
            stem_owner, tracker_id = parsed
            if path.is_symlink():
                ambiguous.append(
                    {
                        "filename": path.name,
                        "tracker": tracker_id,
                        "legacy_owner": stem_owner,
                        "reason": "symlink",
                        "candidates": sorted(known_owners),
                    }
                )
                continue

            if stem_owner in RESERVED_PROFILE_NAMES or not is_valid_named_profile(stem_owner):
                ambiguous.append(
                    {
                        "filename": path.name,
                        "tracker": tracker_id,
                        "legacy_owner": stem_owner,
                        "reason": "reserved_name",
                        "candidates": sorted(known_owners),
                    }
                )
                continue

            canonical_stem = named_profile_key(stem_owner)
            if path.name.startswith("_"):
                canonical.append({"filename": path.name, "tracker": tracker_id, "owner": canonical_stem})
                continue

            candidates = {canonical_stem, *dot_stripped.get(canonical_stem, ())}
            if tracker_id != "trakt":
                # An old secondary filename is also a valid old Trakt filename
                # for a profile ending in the tracker suffix. Media-only
                # profiles need not be listed among dashboard accounts.
                trakt_stem = f"{canonical_stem}_{tracker_id}"
                ambiguous.append(
                    {
                        "filename": path.name,
                        "tracker": tracker_id,
                        "legacy_owner": canonical_stem,
                        "reason": "tracker_suffix_collision",
                        "candidates": sorted({*candidates, trakt_stem, *dot_stripped.get(trakt_stem, ())}),
                        "candidate_trackers": [tracker_id, "trakt"],
                    }
                )
            elif len(candidates) > 1:
                ambiguous.append(
                    {
                        "filename": path.name,
                        "tracker": tracker_id,
                        "legacy_owner": canonical_stem,
                        "reason": "multiple_owners",
                        "candidates": sorted(candidates),
                    }
                )
            else:
                canonical.append({"filename": path.name, "tracker": tracker_id, "owner": canonical_stem})

        return {"migratable": migratable, "ambiguous": ambiguous, "canonical": canonical}

    def migrate_legacy_token_files(
        self, known_usernames: Iterable[str] = (), *, evict_cached: bool = True
    ) -> dict[str, Any]:
        """Inventory legacy files and hold those with uncertain ownership."""
        inventory = self.inventory_legacy_token_files(known_usernames)
        ambiguous = inventory["ambiguous"]
        self._ambiguous_trakt_owners.update(
            item["legacy_owner"]
            for item in ambiguous
            if item["tracker"] == "trakt" and is_valid_named_profile(item["legacy_owner"])
        )
        if evict_cached:
            for owner in self._ambiguous_trakt_owners:
                self._evict_cached_tracker(owner, "trakt")
        for item in ambiguous:
            logger.warning(
                "Preserved ambiguous legacy token file '%s' (%s); explicit admin reassignment is required.",
                item["filename"],
                item["reason"],
            )
        self._legacy_token_report = {"migrated": [], "ambiguous": ambiguous, "canonical": inventory["canonical"]}
        return self.get_legacy_token_report()

    def get_legacy_token_report(self) -> dict[str, Any]:
        """Return a copy of the most recent legacy token inventory/migration report."""
        return {
            "migrated": [dict(entry) for entry in self._legacy_token_report.get("migrated", [])],
            "ambiguous": [dict(entry) for entry in self._legacy_token_report.get("ambiguous", [])],
            "canonical": [dict(entry) for entry in self._legacy_token_report.get("canonical", [])],
        }

    def reassign_legacy_token_file(
        self, filename: str, target_username: str, *, overwrite: bool = False, tracker: str | None = None
    ) -> dict[str, Any]:
        """Explicitly reassign a legacy or ambiguous token file in tokens_dir to a named owner."""
        parsed = parse_token_filename(filename)
        if parsed is None or ".." in filename or "/" in filename or "\\" in filename:
            raise ValueError("Invalid token filename.")
        stem_owner, source_tracker = parsed
        tracker_id = normalize_tracker(tracker) if tracker is not None else source_tracker
        if tracker_id != source_tracker and (
            tracker_id != "trakt" or filename.startswith("_") or source_tracker == "trakt"
        ):
            raise ValueError("The selected tracker cannot match this legacy token filename.")
        src = self.tokens_dir / filename
        if not src.exists():
            raise FileNotFoundError(f"Token file '{filename}' does not exist.")
        if src.is_symlink():
            raise ValueError("Refusing to reassign a symlinked token file.")
        resolved_dir = self.tokens_dir.resolve()
        if not src.resolve().is_relative_to(resolved_dir) or src.resolve().parent != resolved_dir:
            raise ValueError("Token file escapes tokens directory.")

        target_owner = named_profile_key(target_username)
        dst = self.get_tokens_file(target_owner, tracker_id, allow_primary=False)
        if src.resolve() == dst.resolve():
            return {
                "status": "unchanged",
                "source_filename": filename,
                "target_filename": dst.name,
                "target_user": target_owner,
                "tracker": tracker_id,
            }

        if overwrite:
            os.replace(src, dst)
        else:
            self._move_file_exclusive(src, dst)

        if is_valid_named_profile(stem_owner):
            self._evict_cached_tracker(named_profile_key(stem_owner), source_tracker)
        self._evict_cached_tracker(target_owner, tracker_id)
        logger.info("Reassigned token file '%s' -> '%s' for profile '%s'", filename, dst.name, target_owner)
        return {
            "status": "reassigned",
            "source_filename": filename,
            "target_filename": dst.name,
            "target_user": target_owner,
            "tracker": tracker_id,
        }

    def list_configured_users(self) -> list[dict[str, Any]]:
        """List all users with configured token profiles and authentication state."""
        users: list[dict[str, Any]] = []
        cowatch_user = getattr(self.config, "CO_WATCH_USER", "").strip()
        clean_cw = named_profile_key(cowatch_user) if is_valid_named_profile(cowatch_user) else ""

        # 1. Primary (default) profile
        default_client = self.get_client("default")
        default_auth = default_client.is_authenticated()
        default_trackers = self.get_user_trackers_status("default")
        default_trakt = default_trackers.get("trakt", {})
        users.append(
            {
                "username": "default",
                "is_default": True,
                "authenticated": default_auth,
                "tokens_file": str(default_client.tokens_file.name),
                "auth_state": default_trakt.get("auth_state"),
                "needs_reauth": bool(default_trakt.get("needs_reauth", False)),
                "trackers": default_trackers,
            }
        )

        # 2. Per-user tokens in data/tokens/ (exact canonical profile names only)
        seen_cleans = {"default"}
        if self.tokens_dir.exists():
            for path in sorted(self.tokens_dir.glob("*.json")):
                if path.is_symlink():
                    continue
                parsed = parse_token_filename(path.name)
                if parsed is None:
                    continue
                uname, _tracker = parsed
                if not is_valid_named_profile(uname):
                    continue

                clean_u = named_profile_key(uname)
                try:
                    token_path = self.get_tokens_file(clean_u, _tracker, allow_primary=False)
                except ValueError:
                    continue
                if path != token_path:
                    continue
                if clean_u in seen_cleans:
                    continue

                is_cw = bool(clean_cw and clean_u == clean_cw)
                display_uname = cowatch_user if is_cw else clean_u

                client = self.get_client(clean_u, allow_primary=False)
                user_trackers = self.get_user_trackers_status(clean_u, allow_primary=False)
                user_trakt = user_trackers.get("trakt", {})
                users.append(
                    {
                        "username": display_uname,
                        "is_default": False,
                        "is_cowatch_target": is_cw,
                        "authenticated": client.is_authenticated(),
                        "tokens_file": str(path.name),
                        "auth_state": user_trakt.get("auth_state"),
                        "needs_reauth": bool(user_trakt.get("needs_reauth", False)),
                        "trackers": user_trackers,
                    }
                )
                seen_cleans.add(clean_u)

        # 3. Include configured CO_WATCH_USER if set and not already matched above
        if cowatch_user and clean_cw and clean_cw not in seen_cleans:
            cw_client = self.get_client(clean_cw, allow_primary=False)
            cw_trackers = self.get_user_trackers_status(clean_cw, allow_primary=False)
            cw_trakt = cw_trackers.get("trakt", {})
            users.append(
                {
                    "username": cowatch_user,
                    "is_default": False,
                    "is_cowatch_target": True,
                    "authenticated": cw_client.is_authenticated(),
                    "tokens_file": str(cw_client.tokens_file.name),
                    "auth_state": cw_trakt.get("auth_state"),
                    "needs_reauth": bool(cw_trakt.get("needs_reauth", False)),
                    "trackers": cw_trackers,
                }
            )

        return users

    async def close_all(self, *, exclude: tuple[object, ...] = (), invalidate: bool = False) -> None:
        """Close each cached client once, leaving graph-owned clients to its owner."""
        seen = {id(client) for client in exclude}
        clients = list(self._tracker_clients.values())
        self._tracker_clients = {
            key: client for key, client in self._tracker_clients.items() if invalidate and id(client) in seen
        }
        self._clients = {key: client for key, client in self._clients.items() if invalidate and id(client) in seen}
        if invalidate:
            for client in clients:
                if id(client) in seen:
                    continue
                if isinstance(client, (TraktClient, SimklClient, AniListClient, MyAnimeListClient)):
                    client.access_token = None
                if isinstance(client, (TraktClient, SimklClient)):
                    client.account_generation += 1
                if isinstance(client, TraktClient):
                    client._tokens = None
                if isinstance(client, (SimklClient, MyAnimeListClient)):
                    client.refresh_token = None
        failures = []
        for client in clients:
            if id(client) in seen:
                continue
            seen.add(id(client))
            if hasattr(client, "close") and callable(client.close):
                try:
                    await client.close()
                except Exception as error:
                    failures.append(error)
        if failures:
            raise failures[0]


@lru_cache(maxsize=1)
def _legacy_default():
    """Construct the compatibility default only when explicitly requested."""
    Config.ensure_environment()
    return UserClientManager()


def __getattr__(name):
    if name == "user_mgr":
        return _legacy_default()
    raise AttributeError(name)
