"""Shared HTML escaping and feature card template utilities."""

from __future__ import annotations

import html
import urllib.parse
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path

CARDS_TEMPLATES_DIR = Path(__file__).resolve().parents[2] / "templates" / "dashboard" / "cards"


def esc(value: object) -> str:
    """Escape untrusted text for safe insertion into HTML text or attribute contexts."""
    return html.escape("" if value is None else str(value), quote=True)


def safe_http_url(url: object, default: str = "https://trakt.tv") -> str:
    """Return an HTML-escaped http(s) URL or a safe fallback."""
    candidate = str(url or "").strip()
    if not candidate.startswith(("https://", "http://")):
        candidate = default
    return html.escape(candidate, quote=True)


def url_quote(value: object) -> str:
    """Percent-encode a string for query parameters or decodeURIComponent() data attributes."""
    return urllib.parse.quote("" if value is None else str(value), safe="")


def render_template_tokens(template: str, replacements: Mapping[str, str]) -> str:
    """Substitute all explicit {{TOKEN}} placeholders into a dashboard HTML template."""
    rendered = template
    for key, value in replacements.items():
        rendered = rendered.replace(key, value)
    return rendered


@lru_cache(maxsize=32)
def load_card_template(filename: str) -> str:
    """Load and cache a dashboard card HTML template from ``templates/dashboard/cards``."""
    base = CARDS_TEMPLATES_DIR.resolve()
    target = (base / filename).resolve()
    if not target.is_relative_to(base):
        raise ValueError(f"Dashboard card template escapes cards directory: {filename!r}")
    if not target.is_file():
        raise FileNotFoundError(f"Dashboard card template not found: {target}")
    return target.read_text(encoding="utf-8")


def render_card_template(filename: str, replacements: Mapping[str, str]) -> str:
    """Render a cached feature card template with explicit token replacements."""
    return render_template_tokens(load_card_template(filename), replacements)
