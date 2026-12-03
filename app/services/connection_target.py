"""Validate integration destinations before reusing saved credentials."""

import httpx


class ConnectionTargetError(ValueError):
    """The destination or its credential selection is invalid."""


def _parse_base_url(value: str, *, allow_query: bool = False) -> httpx.URL:
    if not value.lower().startswith(("http://", "https://")):
        raise ConnectionTargetError("Server URL must start with http:// or https://")
    try:
        url = httpx.URL(value)
    except (httpx.InvalidURL, ValueError):
        raise ConnectionTargetError("Invalid server URL.") from None
    if not url.host or url.userinfo or "#" in value or "\\" in value or ("?" in value and not allow_query):
        raise ConnectionTargetError("Use a server base URL without credentials, query, or fragment.")
    return url


def same_destination(first: str, second: str) -> bool:
    def normalize(value: str) -> str:
        base, separator, query = value.strip().partition("?")
        return base.rstrip("/") + separator + query

    first, second = normalize(first), normalize(second)
    if first == second:
        return True
    try:
        return _parse_base_url(first, allow_query=True) == _parse_base_url(second, allow_query=True)
    except ConnectionTargetError:
        return False


def connection_target(
    supplied_url: str | None,
    supplied_credential: str | None,
    *,
    saved_url: str,
    saved_credential: str,
    allow_query: bool = False,
) -> tuple[str, str]:
    """Reuse saved credentials only for the corresponding saved base URL."""
    saved_url = saved_url.strip()
    target_url = (supplied_url or "").strip() or saved_url
    if target_url:
        _parse_base_url(target_url.rstrip("/"), allow_query=allow_query)
    credential = (supplied_credential or "").strip()
    if credential and not credential.startswith("●●●●") and "••••" not in credential:
        return target_url, credential
    if saved_credential and not same_destination(target_url, saved_url):
        raise ConnectionTargetError("Enter credentials to test a different server URL.")
    return target_url, saved_credential
