#!/usr/bin/env python3
"""Read-only post-deploy smoke check for Omniscrobble root and subpath deployments."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from urllib.parse import urlparse

import httpx


@dataclass(frozen=True)
class CheckResult:
    name: str
    passed: bool
    detail: str


def _normalize_target(base_url: str) -> tuple[str, str]:
    parsed = urlparse(base_url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Invalid URL '{base_url}': expected http(s)://<host>[:<port>][/<subpath>]")
    origin = f"{parsed.scheme}://{parsed.netloc}"
    root_path = parsed.path.rstrip("/")
    return origin, root_path


def run_smoke_checks(
    base_url: str,
    *,
    client: httpx.Client | None = None,
    timeout: float = 10.0,
    verify: bool = True,
) -> list[CheckResult]:
    """Run read-only GET checks against a deployed Omniscrobble instance."""
    origin, root_path = _normalize_target(base_url)
    owns_client = client is None
    http = client or httpx.Client(timeout=timeout, verify=verify, follow_redirects=False)
    results: list[CheckResult] = []
    try:
        # 1. /health
        health_url = f"{origin}{root_path}/health"
        try:
            resp = http.get(health_url)
            results.append(CheckResult("health", resp.status_code == 200, f"HTTP {resp.status_code} ({health_url})"))
        except httpx.HTTPError as exc:
            results.append(CheckResult("health", False, f"request error: {exc}"))

        # 2. /manifest.json
        manifest_url = f"{origin}{root_path}/manifest.json"
        try:
            resp = http.get(manifest_url)
            expected_prefix = f"{root_path}/"
            if resp.status_code != 200:
                results.append(CheckResult("manifest", False, f"HTTP {resp.status_code} ({manifest_url})"))
            else:
                data = resp.json()
                if not isinstance(data, dict):
                    results.append(CheckResult("manifest", False, f"expected JSON object, got {type(data).__name__}"))
                else:
                    start_url = data.get("start_url")
                    scope = data.get("scope")
                    ok = start_url == expected_prefix and scope == expected_prefix
                    detail = f"start_url={start_url!r}, scope={scope!r} (expected {expected_prefix!r})"
                    results.append(CheckResult("manifest", ok, detail))
        except (httpx.HTTPError, ValueError) as exc:
            results.append(CheckResult("manifest", False, f"invalid manifest response: {exc}"))

        # 3. /sw.js
        sw_url = f"{origin}{root_path}/sw.js"
        try:
            resp = http.get(sw_url)
            body = resp.text
            expected_api = f"'{root_path}/api/'"
            has_api = expected_api in body
            has_placeholder = "{{ROOT_PATH}}" in body
            ok = resp.status_code == 200 and has_api and not has_placeholder
            detail = (
                f"HTTP {resp.status_code}, api_prefix={has_api} ({expected_api!r}), "
                f"unexpanded_placeholder={has_placeholder}"
            )
            results.append(CheckResult("service_worker", ok, detail))
        except httpx.HTTPError as exc:
            results.append(CheckResult("service_worker", False, f"request error: {exc}"))

        # 4. / (dashboard HTML)
        index_url = f"{origin}{root_path}/"
        try:
            resp = http.get(index_url)
            body = resp.text
            expected_meta = f'<meta name="root-path" content="{root_path}">'
            expected_manifest = f"{root_path}/manifest.json"
            expected_static = f"{root_path}/static/"
            has_meta = expected_meta in body
            has_manifest = expected_manifest in body
            has_static = expected_static in body
            has_placeholder = "{{ROOT_PATH}}" in body
            ok = resp.status_code == 200 and has_meta and has_manifest and has_static and not has_placeholder
            detail = (
                f"HTTP {resp.status_code}, meta={has_meta}, manifest={has_manifest}, "
                f"static={has_static}, unexpanded_placeholder={has_placeholder}"
            )
            results.append(CheckResult("dashboard_html", ok, detail))
        except httpx.HTTPError as exc:
            results.append(CheckResult("dashboard_html", False, f"request error: {exc}"))

        # 5. /api/health/details
        details_url = f"{origin}{root_path}/api/health/details"
        try:
            resp = http.get(details_url)
            ok = resp.status_code in (200, 401)
            results.append(
                CheckResult(
                    "health_details",
                    ok,
                    f"HTTP {resp.status_code} (expected 200 or 401) ({details_url})",
                )
            )
        except httpx.HTTPError as exc:
            results.append(CheckResult("health_details", False, f"request error: {exc}"))
    finally:
        if owns_client:
            http.close()

    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--url",
        required=True,
        help="Base URL to check (e.g. https://<your-server-ip-or-domain>/subpath)",
    )
    parser.add_argument("--timeout", type=float, default=10.0, help="Request timeout in seconds (default: 10)")
    parser.add_argument("--insecure", action="store_true", help="Disable TLS certificate verification")
    args = parser.parse_args()

    try:
        results = run_smoke_checks(args.url, timeout=args.timeout, verify=not args.insecure)
    except ValueError as exc:
        parser.error(str(exc))
    failed = 0
    for result in results:
        status = "PASS" if result.passed else "FAIL"
        print(f"[{status}] {result.name}: {result.detail}")
        if not result.passed:
            failed += 1
    if failed:
        print(f"Smoke check failed: {failed}/{len(results)} checks failed.")
        return 1
    print(f"Smoke check passed: {len(results)}/{len(results)} checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
