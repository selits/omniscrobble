"""Validation and SSRF-safe fetching for Content Bridge list sources."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import re
import socket
import uuid
from collections.abc import Mapping
from typing import Any

import httpx

from app.transports import TransportFactory, create_http_client

ALLOWED_SOURCE_TYPES: tuple[str, ...] = ("trakt_watchlist", "trakt_list", "simkl_watchlist", "mdblist_url")
_BLOCKED_HOST_SUFFIXES: tuple[str, ...] = (".local", ".internal", ".localhost")
_SLUG_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_DEFAULT_MAX_BYTES = 2_097_152  # 2 MiB


class ListSourceError(ValueError):
    """Raised when a list source configuration or remote MDBList URL is invalid."""


def _is_forbidden_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def validate_mdblist_url(url: str, *, resolve_dns: bool = True) -> str:
    """Validate that an external MDBList JSON URL is HTTPS and not targeting private/internal hosts."""
    cleaned = str(url or "").strip()
    if not cleaned.lower().startswith("https://"):
        raise ListSourceError("MDBList URL must use https://")
    if "\\" in cleaned or "#" in cleaned:
        raise ListSourceError("MDBList URL must not contain backslashes or fragments.")
    try:
        parsed = httpx.URL(cleaned)
    except (httpx.InvalidURL, ValueError) as exc:
        raise ListSourceError("Invalid MDBList URL.") from exc
    if parsed.userinfo or not parsed.host:
        raise ListSourceError("MDBList URL must include a hostname and no embedded credentials.")

    host = parsed.host.strip().lower().rstrip(".")
    if host == "localhost" or host.endswith(_BLOCKED_HOST_SUFFIXES):
        raise ListSourceError("MDBList URL host is not allowed.")

    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        if _is_forbidden_ip(literal):
            raise ListSourceError("MDBList URL must not target private or loopback IP addresses.")
        return str(parsed)

    if resolve_dns:
        try:
            infos = socket.getaddrinfo(host, parsed.port or 443, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise ListSourceError(f"Could not resolve MDBList host '{host}'.") from exc
        if not infos:
            raise ListSourceError(f"Could not resolve MDBList host '{host}'.")
        for info in infos:
            addr_raw = info[4][0]
            try:
                resolved = ipaddress.ip_address(addr_raw)
            except ValueError as exc:
                raise ListSourceError("Resolved MDBList address is invalid.") from exc
            if _is_forbidden_ip(resolved):
                raise ListSourceError("MDBList URL resolves to a forbidden private or loopback address.")

    return str(parsed)


def _clean_tags(raw_tags: Any) -> list[int]:
    if raw_tags is None or raw_tags == "":
        return []
    if isinstance(raw_tags, str):
        parts = [p.strip() for p in raw_tags.split(",") if p.strip()]
    elif isinstance(raw_tags, list):
        parts = raw_tags
    else:
        raise ListSourceError("tags must be a list of positive integers.")
    tags: list[int] = []
    for part in parts:
        if isinstance(part, bool):
            raise ListSourceError("tags must contain only positive integers.")
        try:
            val = int(part)
        except (TypeError, ValueError) as exc:
            raise ListSourceError("tags must contain only positive integers.") from exc
        if val <= 0:
            raise ListSourceError("tags must contain only positive integers.")
        if val not in tags:
            tags.append(val)
    return tags


def normalize_list_source(raw: Mapping[str, Any], *, resolve_dns: bool = True) -> dict[str, Any]:
    """Validate and normalize a Content Bridge list source entry."""
    source_type = str(raw.get("source_type") or "").strip().lower()
    if source_type not in ALLOWED_SOURCE_TYPES:
        raise ListSourceError(f"source_type must be one of: {', '.join(ALLOWED_SOURCE_TYPES)}.")

    name = str(raw.get("name") or "").strip()
    if not name:
        raise ListSourceError("name is required.")
    name = name[:100]

    raw_id = str(raw.get("id") or "").strip()
    source_id = raw_id if raw_id and _SLUG_RE.match(raw_id) else str(uuid.uuid4())
    enabled = raw.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ListSourceError("enabled must be a boolean.")

    root_folder_raw = raw.get("root_folder")
    root_folder = str(root_folder_raw).strip() if isinstance(root_folder_raw, str) and root_folder_raw.strip() else None

    qp_raw = raw.get("quality_profile_id")
    quality_profile_id: int | None = None
    if qp_raw is not None and qp_raw != "":
        if isinstance(qp_raw, bool):
            raise ListSourceError("quality_profile_id must be a positive integer.")
        try:
            qp_val = int(qp_raw)
        except (TypeError, ValueError) as exc:
            raise ListSourceError("quality_profile_id must be a positive integer.") from exc
        if qp_val <= 0:
            raise ListSourceError("quality_profile_id must be a positive integer.")
        quality_profile_id = qp_val

    tags = _clean_tags(raw.get("tags"))

    normalized: dict[str, Any] = {
        "id": source_id,
        "source_type": source_type,
        "name": name,
        "enabled": enabled,
        "root_folder": root_folder,
        "quality_profile_id": quality_profile_id,
        "tags": tags,
    }

    if source_type == "trakt_list":
        slug = str(raw.get("list_slug") or "").strip()
        if not slug or ".." in slug or not _SLUG_RE.match(slug):
            raise ListSourceError("trakt_list requires a valid list_slug.")
        username_raw = str(raw.get("username") or "").strip()
        if username_raw and (".." in username_raw or not _SLUG_RE.match(username_raw)):
            raise ListSourceError("username contains invalid characters.")
        normalized["list_slug"] = slug
        if username_raw:
            normalized["username"] = username_raw
    elif source_type == "mdblist_url":
        normalized["url"] = validate_mdblist_url(str(raw.get("url") or ""), resolve_dns=resolve_dns)

    return normalized


def _normalize_mdblist_item(raw: Mapping[str, Any]) -> dict[str, Any] | None:
    title = str(raw.get("title") or "").strip()
    if not title:
        return None
    raw_type = str(raw.get("mediatype") or raw.get("media_type") or raw.get("type") or "movie").strip().lower()
    media_type = "show" if raw_type in {"show", "series", "tv"} else "movie"
    year_raw = raw.get("release_year") or raw.get("year")
    year: int | None = None
    if year_raw is not None and not isinstance(year_raw, bool):
        try:
            year = int(year_raw)
        except (TypeError, ValueError):
            year = None
    ids: dict[str, Any] = {}
    nested_raw = raw.get("ids")
    nested_ids: dict[str, Any] = nested_raw if isinstance(nested_raw, dict) else {}
    for key, alt in (("imdb", "imdb_id"), ("tmdb", "id"), ("tvdb", "tvdb_id")):
        val = nested_ids.get(key) or raw.get(alt) or raw.get(key)
        if val is None or isinstance(val, bool):
            continue
        if key == "imdb":
            text = str(val).strip().lower()
            if text:
                ids["imdb"] = text
        else:
            try:
                num = int(str(val).strip())
            except ValueError:
                continue
            if num > 0:
                ids[key] = num
    return {"media_type": media_type, "title": title, "year": year, "ids": ids}


async def fetch_mdblist_json(
    url: str,
    *,
    client: httpx.AsyncClient | None = None,
    transport_factory: TransportFactory | None = None,
    max_bytes: int = _DEFAULT_MAX_BYTES,
    timeout: float = 10.0,
    resolve_dns: bool = True,
) -> list[dict[str, Any]]:
    """Fetch and parse an external MDBList JSON URL with SSRF, redirect, and size guards."""
    safe_url = await asyncio.to_thread(validate_mdblist_url, url, resolve_dns=resolve_dns)
    owned_client = client is None
    active_client = client or create_http_client(timeout=timeout, transport_factory=transport_factory)
    try:
        async with active_client.stream("GET", safe_url, follow_redirects=False, timeout=timeout) as resp:
            if resp.status_code in (301, 302, 303, 307, 308):
                raise ListSourceError("MDBList URL redirects are not allowed.")
            if resp.status_code != 200:
                raise ListSourceError(f"MDBList request failed with HTTP {resp.status_code}.")
            chunks: list[bytes] = []
            total = 0
            async for chunk in resp.aiter_bytes():
                total += len(chunk)
                if total > max_bytes:
                    raise ListSourceError("MDBList response exceeded maximum allowed size.")
                chunks.append(chunk)
        raw_text = b"".join(chunks).decode("utf-8")
        data = json.loads(raw_text)
    except ListSourceError:
        raise
    except (httpx.HTTPError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ListSourceError(f"Failed to fetch or parse MDBList JSON: {type(exc).__name__}") from exc
    finally:
        if owned_client:
            await active_client.aclose()

    if isinstance(data, dict) and isinstance(data.get("items"), list):
        raw_items = data["items"]
    elif isinstance(data, list):
        raw_items = data
    else:
        raise ListSourceError("MDBList JSON must be an array or an object with an 'items' array.")

    items: list[dict[str, Any]] = []
    for entry in raw_items:
        if not isinstance(entry, dict):
            continue
        normalized = _normalize_mdblist_item(entry)
        if normalized is not None:
            items.append(normalized)
    return items
