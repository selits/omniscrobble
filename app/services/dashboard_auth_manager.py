"""Local dashboard identities, password verification, sessions, and role policy."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from app.clocks import Clock, resolve_clock
from app.services.atomic_writer import atomic_write_json
from app.services.persistence_guard import persisted_mutation

_USERNAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{2,31}$")
RESERVED_USERNAMES = frozenset({"default"})
_PBKDF2_ITERATIONS = 310_000
_SESSION_LIFETIME_SECONDS = 12 * 60 * 60
_DUMMY_PASSWORD_RECORD = f"pbkdf2_sha256${_PBKDF2_ITERATIONS}${'00' * 16}${'00' * 32}"
_FAILED_LOGIN_KEY_LIMIT = 1024
_FAILED_LOGIN_AUDIT_PER_MINUTE = 20

ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    "admin": frozenset({"*"}),
    "member": frozenset(
        {
            "view_activity",
            "view_own_analytics",
            "manage_personal_trackers",
            "view_shared_watch_lists",
            "manage_shared_watch_lists",
        }
    ),
}


@dataclass(frozen=True)
class DashboardPrincipal:
    username: str
    role: str
    source: str
    privacy_owner: str | None = None

    @property
    def privacy_owner_id(self) -> str:
        return self.privacy_owner or self.username


@dataclass(frozen=True)
class DashboardSession:
    principal: DashboardPrincipal
    session_token: str
    csrf_token: str


class DashboardAuthManager:
    """Persist account password hashes and hold revocable browser sessions in memory."""

    def __init__(
        self,
        accounts_file: Optional[Path] = None,
        session_lifetime_seconds: int = _SESSION_LIFETIME_SECONDS,
        *,
        clock: Clock | None = None,
    ):
        self._clock = resolve_clock(clock)
        self.accounts_file = Path(
            accounts_file or (Path(__file__).resolve().parents[2] / "data" / "dashboard_accounts.json")
        )
        self.audit_file = self.accounts_file.with_name("dashboard_accounts_audit.json")
        self.session_lifetime_seconds = session_lifetime_seconds
        self._lock = threading.RLock()
        self._accounts: dict[str, dict[str, Any]] = {}
        self._retired_usernames: set[str] = set()
        self._future_schema_version: int | None = None
        self._sessions: dict[str, dict[str, Any]] = {}
        self._failed_logins: dict[str, list[float]] = {}
        self._failed_login_audit_times: list[float] = []
        self._load()

    @staticmethod
    def normalize_username(username: str, *, allow_reserved: bool = False) -> str:
        normalized = str(username or "").strip().lower()
        if not _USERNAME_RE.fullmatch(normalized) or ".." in normalized or normalized.endswith("."):
            raise ValueError(
                "Username must be 3–32 characters and use letters, numbers, dots, underscores, or hyphens."
            )
        if not allow_reserved and normalized in RESERVED_USERNAMES:
            raise ValueError("The username 'default' is reserved for the primary profile and cannot be used.")
        return normalized

    @staticmethod
    def _password_record(password: str, salt: Optional[bytes] = None) -> str:
        password_bytes = str(password).encode("utf-8")
        salt_bytes = salt or secrets.token_bytes(16)
        digest = hashlib.pbkdf2_hmac("sha256", password_bytes, salt_bytes, _PBKDF2_ITERATIONS)
        return f"pbkdf2_sha256${_PBKDF2_ITERATIONS}${salt_bytes.hex()}${digest.hex()}"

    @staticmethod
    def _verify_password(password: str, password_record: str) -> bool:
        try:
            scheme, iterations, salt_hex, expected_hex = password_record.split("$", 3)
            if scheme != "pbkdf2_sha256":
                return False
            actual = hashlib.pbkdf2_hmac(
                "sha256", str(password).encode("utf-8"), bytes.fromhex(salt_hex), int(iterations)
            )
            return hmac.compare_digest(actual.hex(), expected_hex)
        except (ValueError, TypeError):
            return False

    @classmethod
    def validate_backup_accounts(cls, document: dict[str, Any]) -> None:
        """Reject account records that the live roster would drop or cannot authenticate."""
        names: set[str] = set()
        for account in document["accounts"]:
            username = account.get("username")
            password_hash = account.get("password_hash")
            if not isinstance(username, str) or username != username.strip() or not isinstance(password_hash, str):
                raise ValueError("Account username and password hash are required.")
            name = cls.normalize_username(username, allow_reserved=True)
            scheme, iterations, salt, digest = password_hash.split("$")
            role = account.get("role")
            if (
                name in names
                or not isinstance(role, str)
                or role not in ROLE_PERMISSIONS
                or type(account.get("enabled", True)) is not bool
                or scheme != "pbkdf2_sha256"
                or not iterations.isascii()
                or not iterations.isdecimal()
                or len(iterations) > 7
                or not 10_000 <= int(iterations) <= 2_000_000
                or not re.fullmatch(r"[a-fA-F0-9]{32}", salt)
                or not re.fullmatch(r"[a-fA-F0-9]{64}", digest)
            ):
                raise ValueError("Invalid dashboard account record.")
            names.add(name)
        retired = document.get("retired_usernames", [])
        if not isinstance(retired, list) or any(not isinstance(name, str) for name in retired):
            raise ValueError("Invalid retired dashboard usernames.")
        for name in retired:
            cls.normalize_username(name, allow_reserved=True)

    def _load(self) -> None:
        self._future_schema_version = None
        self._retired_usernames = set()
        try:
            payload = json.loads(self.accounts_file.read_text(encoding="utf-8"))
            version = payload.get("version", 0) if isinstance(payload, dict) else None
            if type(version) is int and version > 1:
                self._future_schema_version = version
            entries = payload.get("accounts", []) if isinstance(payload, dict) else []
            self._accounts = {
                str(item["username"]).lower(): item
                for item in entries
                if isinstance(item, dict)
                and item.get("role") in ROLE_PERMISSIONS
                and isinstance(item.get("username"), str)
                and isinstance(item.get("password_hash"), str)
            }
            retired = payload.get("retired_usernames", []) if isinstance(payload, dict) else []
            if isinstance(retired, list):
                self._retired_usernames.update(name for name in retired if isinstance(name, str))
            for name, account in self._accounts.items():
                former_name = account.get("privacy_owner")
                if isinstance(former_name, str) and former_name != name and _USERNAME_RE.fullmatch(former_name):
                    self._retired_usernames.add(former_name)
        except FileNotFoundError:
            self._accounts = {}
        except (OSError, ValueError, TypeError):
            self._accounts = {}

    def reload_accounts(self) -> None:
        """Load restored accounts and revoke all pre-restore browser sessions."""
        with self._lock:
            self._sessions.clear()
            self._failed_logins.clear()
            self._load()

    def _save(self) -> None:
        if self._future_schema_version is not None:
            raise RuntimeError("Dashboard accounts use a newer schema; refusing to overwrite them with this version.")
        atomic_write_json(
            self.accounts_file,
            {
                "version": 1,
                "accounts": list(self._accounts.values()),
                "retired_usernames": sorted(self._retired_usernames),
            },
        )

    @persisted_mutation("_accounts", RuntimeError)
    def create_account(self, username: str, password: str, role: str = "member") -> dict[str, Any]:
        name = self.normalize_username(username)
        if role not in ROLE_PERMISSIONS:
            raise ValueError("Role must be admin or member.")
        if len(password) < 8:
            raise ValueError("Password must be at least 8 characters.")
        with self._lock:
            if name in self._accounts:
                raise ValueError("An account with that username already exists.")
            if name in self._retired_usernames:
                raise ValueError("That username is retired and cannot be reused.")
            now = int(self._clock())
            self._accounts[name] = {
                "username": name,
                "role": role,
                "password_hash": self._password_record(password),
                "enabled": True,
                "created_at": now,
                "updated_at": now,
            }
            self._save()
            return self._public_account(self._accounts[name])

    @staticmethod
    def _public_account(account: dict[str, Any]) -> dict[str, Any]:
        public: dict[str, Any] = {
            key: account[key] for key in ("username", "role", "enabled", "created_at", "updated_at") if key in account
        }
        if account.get("username") in RESERVED_USERNAMES:
            public["requires_rename"] = True
        return public

    def list_accounts(self) -> list[dict[str, Any]]:
        with self._lock:
            return [
                self._public_account(item)
                for item in sorted(self._accounts.values(), key=lambda item: item["username"])
            ]

    def get_account(self, username: str) -> Optional[dict[str, Any]]:
        with self._lock:
            account = self._accounts.get(str(username or "").strip().lower())
            return self._public_account(account) if account else None

    @staticmethod
    def _binding_field(value: object) -> str | None:
        normalized = str(value or "").strip()
        if not normalized or len(normalized) > 512 or any(char.isspace() or char in "/\\?#" for char in normalized):
            return None
        return normalized

    @staticmethod
    def _media_binding_keys(account: dict[str, Any]) -> set[tuple[str, str, str]]:
        bindings = account.get("media_bindings", [])
        if not isinstance(bindings, list):
            return set()
        return {
            (server, instance, upstream)
            for item in bindings
            if isinstance(item, dict)
            and isinstance(server := item.get("server"), str)
            and isinstance(instance := item.get("server_instance_id"), str)
            and isinstance(upstream := item.get("upstream_account_id"), str)
        }

    def _check_media_binding_conflicts(self, username: str, keys: set[tuple[str, str, str]]) -> None:
        if keys and any(
            name != username and account.get("enabled") and not keys.isdisjoint(self._media_binding_keys(account))
            for name, account in self._accounts.items()
        ):
            raise ValueError("This media-server account is already linked to another dashboard account.")

    def get_media_bindings(self, username: str) -> list[dict[str, Any]]:
        """Return non-secret binding status without upstream account identifiers."""
        name = str(username or "").strip().lower()
        with self._lock:
            account = self._accounts.get(name)
            if not account or not account.get("enabled"):
                return []
            bindings = account.get("media_bindings", [])
            if not isinstance(bindings, list):
                return []
            return [
                {"server": item["server"], "verified_at": item["verified_at"]}
                for item in bindings
                if isinstance(item, dict)
                and item.get("server") in {"jellyfin", "emby", "plex"}
                and isinstance(item.get("verified_at"), int)
            ]

    def resolve_media_owner(self, server: str, server_instance_id: str, upstream_account_id: str) -> str | None:
        """Resolve one verified upstream account to its enabled local dashboard owner."""
        source = str(server or "").strip().lower()
        instance = self._binding_field(server_instance_id)
        upstream = self._binding_field(upstream_account_id)
        if source not in {"jellyfin", "emby", "plex"} or instance is None or upstream is None:
            return None
        with self._lock:
            owners = [
                account.get("privacy_owner", name)
                for name, account in self._accounts.items()
                if account.get("enabled") and (source, instance, upstream) in self._media_binding_keys(account)
            ]
        return owners[0] if len(owners) == 1 else None

    @persisted_mutation("_accounts", RuntimeError)
    def bind_media_account(
        self, username: str, server: str, server_instance_id: str, upstream_account_id: str
    ) -> dict[str, Any]:
        """Persist a binding only after an upstream authentication flow verified it."""
        name = str(username or "").strip().lower()
        source = str(server or "").strip().lower()
        instance = self._binding_field(server_instance_id)
        upstream = self._binding_field(upstream_account_id)
        if source not in {"jellyfin", "emby", "plex"} or instance is None or upstream is None:
            raise ValueError("A verified media-server identity is required.")
        with self._lock:
            account = self._accounts.get(name)
            if not account or not account.get("enabled"):
                raise ValueError("An enabled dashboard account is required.")
            self._check_media_binding_conflicts(name, {(source, instance, upstream)})
            bindings = account.get("media_bindings", [])
            if not isinstance(bindings, list):
                bindings = []
            verified_at = int(self._clock())
            binding = {
                "server": source,
                "server_instance_id": instance,
                "upstream_account_id": upstream,
                "verified_at": verified_at,
            }
            bindings = [
                item
                for item in bindings
                if not (
                    isinstance(item, dict)
                    and item.get("server") == source
                    and item.get("server_instance_id") == instance
                )
            ]
            bindings.append(binding)
            account["media_bindings"] = bindings
            account["updated_at"] = verified_at
            self._save()
            return {"server": source, "verified_at": verified_at}

    @persisted_mutation("_accounts", RuntimeError)
    def unbind_media_account(self, username: str, server: str, server_instance_id: str | None = None) -> bool:
        """Remove this owner's upstream links without deleting prior Incognito decisions."""
        name = str(username or "").strip().lower()
        source = str(server or "").strip().lower()
        instance = self._binding_field(server_instance_id) if server_instance_id is not None else None
        if source not in {"jellyfin", "emby", "plex"}:
            raise ValueError("Unsupported media server.")
        with self._lock:
            account = self._accounts.get(name)
            if not account:
                return False
            bindings = account.get("media_bindings", [])
            if not isinstance(bindings, list):
                return False
            remaining = [
                item
                for item in bindings
                if not (
                    isinstance(item, dict)
                    and item.get("server") == source
                    and (instance is None or item.get("server_instance_id") == instance)
                )
            ]
            if len(remaining) == len(bindings):
                return False
            account["media_bindings"] = remaining
            account["updated_at"] = int(self._clock())
            self._save()
            return True

    def authenticate(self, username: str, password: str, client_key: str = "unknown") -> Optional[DashboardSession]:
        name = str(username or "").strip().lower()
        with self._lock:
            now = self._clock()
            for key, stamps in tuple(self._failed_logins.items()):
                fresh = [stamp for stamp in stamps if now - stamp < 60]
                if fresh:
                    self._failed_logins[key] = fresh
                else:
                    self._failed_logins.pop(key, None)
            self._failed_login_audit_times = [stamp for stamp in self._failed_login_audit_times if now - stamp < 60]
            if client_key not in self._failed_logins and len(self._failed_logins) >= _FAILED_LOGIN_KEY_LIMIT:
                self._failed_logins.pop(next(iter(self._failed_logins)))
            attempts = [stamp for stamp in self._failed_logins.get(client_key, []) if now - stamp < 60]
            if len(attempts) >= 10:
                self._failed_logins[client_key] = attempts
                return None
            account = self._accounts.get(name)
            password_record = str(account.get("password_hash") or "") if account else _DUMMY_PASSWORD_RECORD
            password_matches = self._verify_password(password, password_record)
            if not account or not account.get("enabled") or not password_matches:
                if not attempts and len(self._failed_login_audit_times) < _FAILED_LOGIN_AUDIT_PER_MINUTE:
                    attempted_name = name[:128] or "unknown"
                    self.record_audit("anonymous", "login_failed", attempted_name)
                    self._failed_login_audit_times.append(now)
                attempts.append(now)
                self._failed_logins[client_key] = attempts
                return None
            self._failed_logins.pop(client_key, None)
            session_token = secrets.token_urlsafe(32)
            csrf_token = secrets.token_urlsafe(24)
            self._sessions[hashlib.sha256(session_token.encode()).hexdigest()] = {
                "username": name,
                "csrf_hash": hashlib.sha256(csrf_token.encode()).hexdigest(),
                "expires_at": now + self.session_lifetime_seconds,
            }
            session = DashboardSession(
                DashboardPrincipal(name, account["role"], "local_account", account.get("privacy_owner")),
                session_token,
                csrf_token,
            )
            self.record_audit(name, "login", name)
            return session

    def resolve_session(self, session_token: str) -> Optional[DashboardPrincipal]:
        if not session_token:
            return None
        key = hashlib.sha256(session_token.encode()).hexdigest()
        with self._lock:
            session = self._sessions.get(key)
            if not session:
                return None
            if self._clock() >= session["expires_at"]:
                self._sessions.pop(key, None)
                return None
            account = self._accounts.get(session["username"])
            if not account or not account.get("enabled"):
                self._sessions.pop(key, None)
                return None
            return DashboardPrincipal(
                account["username"], account["role"], "local_account", account.get("privacy_owner")
            )

    def session_has_csrf(self, session_token: str, csrf_token: str) -> bool:
        if not session_token or not csrf_token:
            return False
        key = hashlib.sha256(session_token.encode()).hexdigest()
        supplied = hashlib.sha256(csrf_token.encode()).hexdigest()
        with self._lock:
            session = self._sessions.get(key)
            return bool(
                session
                and self._clock() < session["expires_at"]
                and hmac.compare_digest(session["csrf_hash"], supplied)
            )

    def revoke_session(self, session_token: str) -> None:
        if session_token:
            with self._lock:
                self._sessions.pop(hashlib.sha256(session_token.encode()).hexdigest(), None)

    def rename_account(self, old_username: str, new_username: str) -> Optional[dict[str, Any]]:
        """Rename an existing dashboard account while preserving password, role, and bindings."""
        return self.update_account(old_username, new_username=new_username)

    @persisted_mutation(("_accounts", "_retired_usernames"), RuntimeError)
    def update_account(
        self,
        username: str,
        *,
        role: Optional[str] = None,
        password: Optional[str] = None,
        enabled: Optional[bool] = None,
        new_username: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        name = str(username or "").strip().lower()
        with self._lock:
            account = self._accounts.get(name)
            if not account:
                return None
            target_name = name
            if new_username is not None:
                target_name = self.normalize_username(new_username)
                if target_name != name and target_name in self._accounts:
                    raise ValueError("An account with that username already exists.")
                if target_name != name and target_name in self._retired_usernames:
                    raise ValueError("That username is retired and cannot be reused.")
            if enabled and not account.get("enabled"):
                self._check_media_binding_conflicts(name, self._media_binding_keys(account))
            if role is not None:
                if role not in ROLE_PERMISSIONS:
                    raise ValueError("Role must be admin or member.")
                account["role"] = role
            if password is not None:
                if len(password) < 8:
                    raise ValueError("Password must be at least 8 characters.")
                account["password_hash"] = self._password_record(password)
            if enabled is not None:
                account["enabled"] = bool(enabled)
            renamed = target_name != name
            if renamed:
                account.setdefault("privacy_owner", name)
                self._retired_usernames.add(name)
                del self._accounts[name]
                account["username"] = target_name
                self._accounts[target_name] = account
            account["updated_at"] = int(self._clock())
            self._save()
            if renamed or not account["enabled"] or password is not None or role is not None:
                self._revoke_user_sessions(name)
                if renamed:
                    self._revoke_user_sessions(target_name)
            return self._public_account(account)

    def delete_account(self, username: str) -> bool:
        return self.delete_account_and_get_owner(username) is not None

    @persisted_mutation(("_accounts", "_retired_usernames"), RuntimeError)
    def delete_account_and_get_owner(self, username: str) -> str | None:
        """Delete the account and return its stable Incognito owner key."""
        name = str(username or "").strip().lower()
        with self._lock:
            account = self._accounts.pop(name, None)
            if account is None:
                return None
            self._retired_usernames.add(name)
            self._save()
            self._revoke_user_sessions(name)
            return str(account.get("privacy_owner", name))

    def _revoke_user_sessions(self, username: str) -> None:
        for token_hash, session in list(self._sessions.items()):
            if session.get("username") == username:
                self._sessions.pop(token_hash, None)

    def record_audit(self, actor: str, action: str, subject: str) -> None:
        """Persist a bounded audit trail without passwords, tokens, or request payloads."""
        with self._lock:
            try:
                existing = json.loads(self.audit_file.read_text(encoding="utf-8"))
                entries = existing if isinstance(existing, list) else []
            except (FileNotFoundError, OSError, ValueError):
                entries = []
            entries.append({"timestamp": int(self._clock()), "actor": actor, "action": action, "subject": subject})
            atomic_write_json(self.audit_file, entries[-500:])

    @staticmethod
    def has_permission(role: str, permission: str) -> bool:
        permissions = ROLE_PERMISSIONS.get(role, frozenset())
        return "*" in permissions or permission in permissions
