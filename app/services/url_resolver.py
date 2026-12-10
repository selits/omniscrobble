"""Resolve and validate the configured user-facing Omniscrobble address."""

from __future__ import annotations

import ipaddress
import re
from typing import Protocol
from urllib.parse import quote, urlencode, urlsplit, urlunsplit


class ExternalUrlError(ValueError):
    """Raised when an external application URL is unsafe or malformed."""


class _ExternalUrlSettings(Protocol):
    def get_external_url_override(self) -> str: ...


def normalize_external_url(value: object) -> str:
    """Validate and normalize an absolute HTTP(S) URL, retaining any path prefix."""
    candidate = str(value or "").strip()
    if not candidate:
        return ""
    if any(ord(char) < 32 or char.isspace() for char in candidate):
        raise ExternalUrlError("External URL must not contain whitespace or control characters.")
    try:
        parts = urlsplit(candidate)
        hostname = parts.hostname
        _ = parts.port
    except ValueError as exc:
        raise ExternalUrlError("External URL is malformed.") from exc
    if parts.scheme.lower() not in {"http", "https"}:
        raise ExternalUrlError("External URL must use http:// or https://.")
    if not hostname or parts.username is not None or parts.password is not None:
        raise ExternalUrlError("External URL must include a host and must not contain credentials.")
    if parts.query or parts.fragment:
        raise ExternalUrlError("External URL must not contain a query string or fragment.")
    if any(char in hostname for char in "<>\"'\\"):
        raise ExternalUrlError("External URL host is invalid.")
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        if hostname.lower() != "localhost" and (
            len(hostname) > 253
            or any(
                not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
                for label in hostname.rstrip(".").split(".")
            )
        ):
            raise ExternalUrlError("External URL host must be a valid hostname or IP address.")
    path = quote(parts.path.rstrip("/"), safe="/%:@-._~!$&+,;=")
    return urlunsplit((parts.scheme.lower(), parts.netloc, path, "", ""))


def is_safe_external_action_url(value: object) -> bool:
    """Return whether a URL is absolute HTTP(S) and safe to put in a notification."""
    candidate = str(value or "").strip()
    if not candidate or any(ord(char) < 32 or char.isspace() for char in candidate):
        return False
    try:
        parts = urlsplit(candidate)
        if parts.fragment:
            return False
        base = urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
        return bool(normalize_external_url(base))
    except (ExternalUrlError, ValueError):
        return False


class ExternalUrlResolver:
    """Read the runtime override first, then the existing EXTERNAL_URL environment value."""

    def __init__(self, config: object, settings: _ExternalUrlSettings | None = None) -> None:
        self.config = config
        self.settings = settings

    def configured_base_url(self) -> str | None:
        override = ""
        if self.settings is not None:
            override = self.settings.get_external_url_override()
        raw = override or getattr(self.config, "EXTERNAL_URL", "")
        try:
            return normalize_external_url(raw) or None
        except ExternalUrlError:
            return None

    def build(self, path: str, *, query: dict[str, str] | None = None) -> str | None:
        base = self.configured_base_url()
        if not base:
            return None
        route = "/" + str(path or "").lstrip("/")
        result = base + route
        if query:
            result += "?" + urlencode(query)
        return result
