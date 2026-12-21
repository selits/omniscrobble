"""Unit tests for the read-only post-deploy smoke check CLI."""

from __future__ import annotations

import httpx
import pytest

from scripts.smoke_check import run_smoke_checks


def _make_transport(
    root_path: str = "",
    *,
    details_status: int = 200,
    health_status: int = 200,
    manifest_scope: str | None = None,
    html_extra: str = "",
) -> httpx.MockTransport:
    expected_prefix = f"{root_path}/"

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == f"{root_path}/health":
            return httpx.Response(health_status, json={"status": "ok"})
        if path == f"{root_path}/manifest.json":
            return httpx.Response(
                200,
                json={
                    "start_url": expected_prefix,
                    "scope": expected_prefix if manifest_scope is None else manifest_scope,
                },
            )
        if path == f"{root_path}/sw.js":
            body = f"if (url.pathname.startsWith('{root_path}/api/')) return;"
            return httpx.Response(200, text=body, headers={"content-type": "application/javascript"})
        if path == f"{root_path}/":
            html = (
                f'<meta name="root-path" content="{root_path}">'
                f'<link rel="manifest" href="{root_path}/manifest.json">'
                f'<script src="{root_path}/static/dashboard.js"></script>'
                f"{html_extra}"
            )
            return httpx.Response(200, text=html, headers={"content-type": "text/html"})
        if path == f"{root_path}/api/health/details":
            return httpx.Response(details_status, json={"status": "ok"})
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def test_smoke_check_passes_for_root_deployment() -> None:
    with httpx.Client(transport=_make_transport("")) as client:
        results = run_smoke_checks("https://example.test", client=client)
    assert len(results) == 5
    assert all(r.passed for r in results), results


def test_smoke_check_passes_for_subpath_deployment() -> None:
    with httpx.Client(transport=_make_transport("/omniscrobble")) as client:
        results = run_smoke_checks("https://example.test/omniscrobble/", client=client)
    assert len(results) == 5
    assert all(r.passed for r in results), results


def test_smoke_check_accepts_locked_health_details_401() -> None:
    with httpx.Client(transport=_make_transport("/omniscrobble", details_status=401)) as client:
        results = run_smoke_checks("https://example.test/omniscrobble", client=client)
    by_name = {r.name: r for r in results}
    assert by_name["health_details"].passed


def test_smoke_check_detects_failures() -> None:
    transport = _make_transport(
        "/omniscrobble",
        health_status=503,
        manifest_scope="/",
        html_extra="<span>{{ROOT_PATH}}</span>",
    )
    with httpx.Client(transport=transport) as client:
        results = run_smoke_checks("https://example.test/omniscrobble", client=client)
    by_name = {r.name: r for r in results}
    assert not by_name["health"].passed
    assert not by_name["manifest"].passed
    assert not by_name["dashboard_html"].passed
    assert by_name["service_worker"].passed
    assert by_name["health_details"].passed


def test_smoke_check_rejects_subpath_sw_on_root_deploy() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/sw.js":
            return httpx.Response(200, text="if (url.pathname.startsWith('/wrong-subpath/api/')) return;")
        if request.url.path == "/manifest.json":
            return httpx.Response(200, json={"start_url": "/", "scope": "/"})
        if request.url.path == "/":
            return httpx.Response(
                200,
                text=(
                    '<meta name="root-path" content="">'
                    '<link rel="manifest" href="/manifest.json">'
                    '<script src="/static/dashboard.js"></script>'
                ),
            )
        return httpx.Response(200, json={"status": "ok"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        results = run_smoke_checks("https://example.test", client=client)
    by_name = {r.name: r for r in results}
    assert not by_name["service_worker"].passed


def test_smoke_check_handles_non_object_manifest_json() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/manifest.json":
            return httpx.Response(200, json=[])
        return httpx.Response(200, text="")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        results = run_smoke_checks("https://example.test", client=client)
    by_name = {r.name: r for r in results}
    assert not by_name["manifest"].passed
    assert "JSON object" in by_name["manifest"].detail


def test_smoke_check_rejects_invalid_url() -> None:
    with pytest.raises(ValueError, match="Invalid URL"):
        run_smoke_checks("not-a-url")
