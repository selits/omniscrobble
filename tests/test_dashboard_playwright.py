"""Real-browser dashboard layout and keyboard interaction checks."""

import asyncio
import json
import os
import socket
from pathlib import Path
from urllib.parse import urlparse

import pytest
import pytest_asyncio
import uvicorn
from playwright.async_api import Browser, Page, Route, async_playwright, expect
from playwright.async_api import Error as PlaywrightError

from app.application import create_production_app
from app.main import APP_VERSION
from app.plex_parser import ParsedMedia
from app.services.automation_rules import AutomationRulesManager
from app.services.dashboard_auth_manager import DashboardAuthManager
from app.services.operation_conversion import saved_observation_context, source_facts_from_media
from app.services.watch_list_manager import WatchListManager
from tests.helpers import make_async_test_client
from tests.test_composition import owned_config

_ALL_ENGINES = ("chromium", "firefox", "webkit")


def _resolve_selected_engines() -> tuple[str, ...]:
    raw = os.environ.get("PLAYWRIGHT_BROWSERS", "").strip()
    if not raw:
        return _ALL_ENGINES
    tokens = [token.strip().lower() for token in raw.split(",") if token.strip()]
    invalid = [token for token in tokens if token not in _ALL_ENGINES]
    if invalid:
        raise ValueError(
            f"Unknown PLAYWRIGHT_BROWSERS value(s): {', '.join(invalid)}. Expected one of: {', '.join(_ALL_ENGINES)}."
        )
    return tuple(dict.fromkeys(tokens)) or _ALL_ENGINES


_SELECTED_ENGINES = _resolve_selected_engines()


class _BrowserPool:
    """Lazily launch and reuse one browser process per engine for the test session."""

    def __init__(self, playwright) -> None:
        self._playwright = playwright
        self._browsers: dict[str, Browser] = {}
        self._skip_reasons: dict[str, str] = {}

    async def get(self, engine_name: str) -> Browser:
        if engine_name in self._skip_reasons:
            pytest.skip(self._skip_reasons[engine_name])
        cached = self._browsers.get(engine_name)
        if cached is not None:
            if cached.is_connected():
                return cached
            self._browsers.pop(engine_name, None)

        engine = getattr(self._playwright, engine_name)
        launch_options: dict[str, object] = {}
        if not Path(engine.executable_path).is_file():
            reason = f"Playwright {engine_name} browser is not installed"
            self._skip_reasons[engine_name] = reason
            pytest.skip(reason)
        if engine_name == "chromium":
            launch_options["args"] = ["--disable-breakpad", "--disable-crash-reporter"]
        try:
            launched = await engine.launch(**launch_options)
        except PlaywrightError as error:
            if "Host system is missing dependencies to run browsers" in str(error):
                reason = f"Playwright {engine_name} host dependencies are unavailable"
                self._skip_reasons[engine_name] = reason
                pytest.skip(reason)
            if engine_name == "chromium" and "setsockopt: Operation not permitted" in str(error):
                reason = "System Chromium crash reporting is blocked by this host's sandbox"
                self._skip_reasons[engine_name] = reason
                pytest.skip(reason)
            raise
        self._browsers[engine_name] = launched
        return launched

    async def close_all(self) -> None:
        first_error: Exception | None = None
        for launched in list(self._browsers.values()):
            try:
                if launched.is_connected():
                    await launched.close()
            except Exception as error:  # pragma: no cover - defensive teardown
                if first_error is None:
                    first_error = error
        self._browsers.clear()
        if first_error is not None:
            raise first_error


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def _playwright_pool():
    """Keep a single Playwright driver and browser pool open across the test session."""
    async with async_playwright() as playwright:
        pool = _BrowserPool(playwright)
        try:
            yield pool
        finally:
            await pool.close_all()


@pytest_asyncio.fixture(loop_scope="session", params=_SELECTED_ENGINES, ids=_SELECTED_ENGINES)
async def browser(request: pytest.FixtureRequest, _playwright_pool: _BrowserPool) -> Browser:
    """Return the session-reused Playwright engine; each test isolates via a fresh context."""
    return await _playwright_pool.get(request.param)


@pytest_asyncio.fixture(loop_scope="session")
async def dashboard_page(browser: Browser, runtime) -> Page:
    """Load the rendered demo and assets while isolating API calls from user data."""
    client = make_async_test_client(runtime.app)
    context = None
    page = None
    closed = False
    try:
        context = await browser.new_context(viewport={"width": 390, "height": 844})
        page = await context.new_page()

        async def serve_dashboard(route: Route) -> None:
            if closed:
                return
            parsed = urlparse(route.request.url)
            if parsed.hostname != "dashboard.test":
                await route.abort()
                return

            path = parsed.path
            if path == "/demo" or path.startswith("/static/") or path == "/manifest.json":
                response = await client.get(path + (f"?{parsed.query}" if parsed.query else ""))
                await route.fulfill(
                    status=response.status_code,
                    content_type=response.headers.get("content-type", "text/plain"),
                    body=response.content,
                )
                return

            if path.startswith("/api/"):
                response = await client.request(
                    route.request.method,
                    path + (f"?{parsed.query}" if parsed.query else ""),
                    content=route.request.post_data,
                    headers={"content-type": route.request.headers.get("content-type", "application/json")},
                )
                fulfill_headers = {}
                if "content-disposition" in response.headers:
                    fulfill_headers["content-disposition"] = response.headers["content-disposition"]
                await route.fulfill(
                    status=response.status_code,
                    content_type=response.headers.get("content-type", "application/json"),
                    headers=fulfill_headers or None,
                    body=response.content,
                )
                return

            await route.fulfill(status=204, body="")

        await page.route("**/*", serve_dashboard)
        await page.goto("http://dashboard.test/demo", wait_until="domcontentloaded")
        await page.locator("#workspace-nav").wait_for(state="visible")
        await page.wait_for_function("document.documentElement.dataset.workspacesReady === 'true'")
        await page.locator("#events-tbody .activity-row").first.wait_for(state="visible")
        yield page
    finally:
        closed = True
        if page is not None:
            await page.unroute_all(behavior="ignoreErrors")
        if context is not None:
            await context.close()
        await client.aclose()


@pytest_asyncio.fixture(loop_scope="session")
async def admin_dashboard_page(browser: Browser, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runtime) -> Page:
    """Use admin UI with an isolated watch-list file for write-flow coverage."""
    monkeypatch.setattr(runtime, "watch_list_mgr", WatchListManager(tmp_path / "watch-lists.json"))
    client = make_async_test_client(runtime.app)
    context = None
    page = None
    closed = False
    try:
        context = await browser.new_context(viewport={"width": 1280, "height": 900})
        page = await context.new_page()

        async def serve_dashboard(route: Route) -> None:
            if closed:
                return
            parsed = urlparse(route.request.url)
            if parsed.hostname != "dashboard.test":
                await route.abort()
                return
            path = parsed.path
            query = f"?{parsed.query}" if parsed.query else ""
            headers = {
                "content-type": route.request.headers.get("content-type", "application/json"),
                "x-webhook-secret": route.request.headers.get("x-webhook-secret", ""),
            }
            browser_headers = await route.request.all_headers()
            if closed:
                return
            for header in ("cookie", "x-csrf-token"):
                if header in browser_headers:
                    headers[header] = browser_headers[header]
            if "cookie" not in headers:
                # WebKit can omit cookies from intercepted requests. Mirror the
                # browser's cookies for this URL into the in-process ASGI request.
                cookies = await page.context.cookies(route.request.url)
                if closed:
                    return
                if cookies:
                    headers["cookie"] = "; ".join(f"{cookie['name']}={cookie['value']}" for cookie in cookies)
            if path == "/" or path.startswith("/static/") or path == "/manifest.json":
                response = await client.get(path + query, headers=headers)
            elif path.startswith("/api/"):
                response = await client.request(
                    route.request.method, path + query, content=route.request.post_data, headers=headers
                )
            else:
                await route.fulfill(status=204, body="")
                return
            fulfill_headers = {}
            if "content-disposition" in response.headers:
                fulfill_headers["content-disposition"] = response.headers["content-disposition"]
            await route.fulfill(
                status=response.status_code,
                content_type=response.headers.get("content-type", "text/plain"),
                headers=fulfill_headers or None,
                body=response.content,
            )

        await page.route("**/*", serve_dashboard)
        await page.set_extra_http_headers({"x-webhook-secret": runtime.Config.WEBHOOK_SECRET or ""})
        await page.goto("http://dashboard.test/", wait_until="domcontentloaded")
        await page.locator("#workspace-nav").wait_for(state="visible")
        await page.wait_for_function("document.documentElement.dataset.workspacesReady === 'true'")
        await page.locator("#view-watch-lists #card-watch-lists #watch-list-select").wait_for(state="attached")
        yield page
    finally:
        closed = True
        if page is not None:
            await page.unroute_all(behavior="ignoreErrors")
        if context is not None:
            await context.close()
        await client.aclose()


@pytest.mark.parametrize(
    ("width", "height", "mobile"),
    [
        (320, 740, True),
        (390, 844, True),
        (768, 1024, False),
        (1440, 1000, False),
    ],
)
@pytest.mark.asyncio(loop_scope="session")
async def test_dashboard_layout_at_common_viewports(
    dashboard_page: Page, width: int, height: int, mobile: bool
) -> None:
    """Keep the main workspace and activity content inside the viewport."""
    page = dashboard_page
    await page.set_viewport_size({"width": width, "height": height})
    await page.reload(wait_until="domcontentloaded")
    await page.locator("#events-tbody .activity-row").first.wait_for(state="visible")

    for selector in (".health-strip", "#workspace-nav", "#view-operations", "#card-activity"):
        bounds = await page.locator(selector).bounding_box()
        assert bounds is not None, f"{selector} should be visible at {width}px"
        assert bounds["x"] >= -1, f"{selector} starts outside the viewport at {width}px"
        assert bounds["x"] + bounds["width"] <= width + 1, f"{selector} overflows at {width}px"

    activity_row = page.locator("#events-tbody .activity-row").first
    row_bounds = await activity_row.bounding_box()
    assert row_bounds is not None
    assert row_bounds["x"] + row_bounds["width"] <= width + 1

    if width <= 900:
        assert await activity_row.evaluate("element => getComputedStyle(element).display") == "flex"
        assert await activity_row.evaluate("element => getComputedStyle(element).flexDirection") == "column"
        for cell in await activity_row.locator("td[data-label]").all():
            assert await cell.evaluate("element => getComputedStyle(element, '::before').content") != "none"
            bounds = await cell.bounding_box()
            assert bounds is not None
            assert bounds["width"] >= row_bounds["width"] - 28
    else:
        assert await activity_row.evaluate("element => getComputedStyle(element).display") == "table-row"

    if mobile:
        nav_position = await page.locator("#workspace-nav").evaluate("element => getComputedStyle(element).position")
        assert nav_position == "fixed"
        nav_button = await page.locator("#tab-operations").bounding_box()
        assert nav_button["height"] >= 44


@pytest.mark.parametrize("width", [320, 390, 768])
@pytest.mark.asyncio(loop_scope="session")
async def test_mobile_activity_fields_do_not_overlap_and_controls_have_consistent_height(
    dashboard_page: Page, width: int
) -> None:
    """Keep long activity values and touch controls readable on narrow phones."""
    page = dashboard_page
    await page.set_viewport_size({"width": width, "height": 844})
    await page.evaluate("""() => {
        const row = document.createElement('tr');
        row.className = 'activity-row';
        row.innerHTML = `
            <td class="activity-time" data-label="When">2026-10-09 04:13:35</td>
            <td class="activity-title" data-label="Title">A long sample title for a phone width</td>
            <td data-label="Type"><span class="activity-type">episode</span></td>
            <td class="activity-user" data-label="User"><div class="activity-user-content">
                <span class="activity-server-badge">Plex</span><span>selits</span></div></td>
            <td data-label="Action"><span class="activity-action">
                pause (100.0%) with an intentionally long action label</span></td>
            <td data-label="Status"><div class="activity-status-group">
                <span class="activity-status-badge activity-status-failed">Failed</span>
                <span class="tracker-delivery-badges">
                    <span class="tracker-delivery-badge tracker-delivery-failed">TRK ×</span>
                    <span class="tracker-delivery-badge tracker-delivery-success">SKL ✓</span>
                </span></div></td>
            <td class="activity-actions-cell"><div class="activity-row-actions">
                <button class="btn-sm activity-row-button">Details</button>
                <button class="btn-sm activity-row-button">Retry</button></div></td>`;
        document.querySelector('#events-tbody').appendChild(row);
    }""")

    measurements = await page.locator("#events-tbody .activity-row").last.evaluate("""row => {
        const rect = element => {
            const box = element.getBoundingClientRect();
            return {x: box.x, y: box.y, right: box.right, bottom: box.bottom, width: box.width, height: box.height};
        };
        const fields = [...row.querySelectorAll('td[data-label]')]
            .filter(cell => ['Type', 'User', 'Action', 'Status'].includes(cell.dataset.label))
            .map(cell => ({
                cell: rect(cell),
                content: rect(cell.querySelector(
                    '.activity-type, .activity-user-content, .activity-action, .activity-status-group'
                )),
            }));
        const typeStyle = getComputedStyle(row.querySelector('.activity-type'));
        const actionStyle = getComputedStyle(row.querySelector('.activity-action'));
        const fieldCells = [...row.querySelectorAll('td[data-label]')].map(rect).sort((a, b) => a.y - b.y);
        const actionButtons = [...document.querySelectorAll('.activity-actions > .btn-sm')].map(button => {
            const box = button.getBoundingClientRect();
            return {width: Math.round(box.width), height: Math.round(box.height)};
        });
        const filterButtonHeights = [...document.querySelectorAll('.activity-filter-chip')]
            .map(button => Math.round(button.getBoundingClientRect().height));
        return {row: rect(row), fields, fieldCells, actionButtons, filterButtonHeights,
            typeStyle: {
                background: typeStyle.backgroundColor,
                border: typeStyle.borderTopWidth,
                padding: typeStyle.padding,
            },
            actionStyle: {
                background: actionStyle.backgroundColor,
                border: actionStyle.borderTopWidth,
                padding: actionStyle.padding,
            }};
    }""")

    assert measurements["row"]["width"] <= width
    for style in (measurements["typeStyle"], measurements["actionStyle"]):
        assert style["background"] == "rgba(0, 0, 0, 0)"
        assert style["border"] == "0px"
        assert style["padding"] == "0px"
    for field in measurements["fields"]:
        assert field["cell"]["width"] >= measurements["row"]["width"] - 28
        assert field["content"]["x"] >= field["cell"]["x"] + 60
        assert field["content"]["right"] <= field["cell"]["right"] + 1
    for previous, current in zip(measurements["fieldCells"], measurements["fieldCells"][1:]):
        assert current["y"] >= previous["bottom"] - 1
    if width <= 390:
        assert measurements["actionButtons"] and min(button["height"] for button in measurements["actionButtons"]) >= 40
        assert len({button["width"] for button in measurements["actionButtons"]}) == 1
        assert measurements["filterButtonHeights"] and min(measurements["filterButtonHeights"]) >= 40
        assert len(set(measurements["filterButtonHeights"])) == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_logs_copy_uses_legacy_fallback_when_clipboard_api_is_unavailable(dashboard_page: Page) -> None:
    page = dashboard_page
    await page.evaluate("""() => {
        Object.defineProperty(navigator, 'clipboard', {configurable: true, value: undefined});
        window.copyFallbackText = '';
        document.execCommand = command => {
            if (command === 'copy') window.copyFallbackText = document.activeElement.value;
            return command === 'copy';
        };
    }""")
    await page.evaluate("openLogsModal()")
    await page.locator("#copy-logs-btn").wait_for(state="visible")
    await page.wait_for_function("document.querySelector('#logs-count-label')?.textContent !== 'Loading...' ")

    await page.locator("#copy-logs-btn").click()

    assert await page.locator("#copy-logs-btn").inner_text() == "✓ Copied!"
    assert await page.evaluate("window.copyFallbackText.length > 0")


@pytest.mark.asyncio(loop_scope="session")
async def test_playback_state_label_keeps_text_background_transparent(dashboard_page: Page) -> None:
    page = dashboard_page
    styles = await page.evaluate("""() => {
        return ['paused', 'finished'].map(state => {
            const card = document.createElement('div');
            card.className = `playback-card playback-state-${state}`;
            const label = document.createElement('span');
            label.className = 'playback-state-label';
            label.textContent = state === 'finished' ? 'Playback Ended' : 'Paused';
            const indicator = document.createElement('span');
            indicator.className = 'pulse-indicator';
            card.append(label, indicator);
            document.body.appendChild(card);
            return {
                state,
                text: getComputedStyle(label).color,
                background: getComputedStyle(label).backgroundColor,
                indicatorBackground: getComputedStyle(indicator).backgroundColor
            };
        });
    }""")

    for state in styles:
        assert state["background"] == "rgba(0, 0, 0, 0)"
        assert state["text"] != "rgba(0, 0, 0, 0)"
        assert state["indicatorBackground"] != "rgba(0, 0, 0, 0)"


@pytest.mark.asyncio(loop_scope="session")
async def test_quick_mark_modal_scrolls_to_bottom_on_mobile(dashboard_page: Page) -> None:
    """Keep the direct-entry fields reachable inside a phone-sized modal."""
    page = dashboard_page
    await page.set_viewport_size({"width": 390, "height": 600})
    await page.evaluate("document.querySelector('#scrobble-modal').style.display = 'flex'")
    await page.evaluate("switchScrobbleTab('direct')")
    await page.evaluate(
        "document.querySelector('#direct-type-select').value = 'movie'; toggleDirectMediaFields('movie')"
    )
    dialog = page.locator("#scrobble-modal .modal-dialog")
    bounds = await dialog.bounding_box()
    assert bounds is not None
    assert bounds["y"] >= 0
    assert bounds["y"] + bounds["height"] <= 600
    scroll_metrics = await dialog.evaluate(
        "element => ({scrollHeight: element.scrollHeight, clientHeight: element.clientHeight, "
        "directDisplay: getComputedStyle(document.querySelector('#scrobble-view-direct')).display})"
    )
    assert scroll_metrics["scrollHeight"] > scroll_metrics["clientHeight"], scroll_metrics

    last_field = page.locator("#direct-id-input")
    await dialog.evaluate("element => element.scrollTo(0, element.scrollHeight)")
    field_bounds = await last_field.bounding_box()
    dialog_bounds = await dialog.bounding_box()
    assert field_bounds and dialog_bounds
    assert field_bounds["y"] + field_bounds["height"] <= dialog_bounds["y"] + dialog_bounds["height"]
    assert await dialog.evaluate("element => element.scrollTop > 0")


@pytest.mark.asyncio(loop_scope="session")
async def test_mobile_emulation_keeps_activity_content_inside_cells(browser: Browser, runtime) -> None:
    """Exercise responsive activity layout with Chromium's mobile viewport behavior."""
    if browser.browser_type.name != "chromium":
        pytest.skip("mobile emulation is covered with Chromium")

    client = make_async_test_client(runtime.app)
    context = None
    page = None
    closed = False
    try:
        context = await browser.new_context(
            viewport={"width": 390, "height": 844},
            device_scale_factor=2,
            is_mobile=True,
            has_touch=True,
        )
        page = await context.new_page()

        async def serve_dashboard(route: Route) -> None:
            if closed:
                return
            parsed = urlparse(route.request.url)
            if parsed.hostname != "dashboard.test":
                await route.abort()
                return
            if parsed.path == "/demo" or parsed.path.startswith("/static/") or parsed.path == "/manifest.json":
                response = await client.get(parsed.path + (f"?{parsed.query}" if parsed.query else ""))
                await route.fulfill(
                    status=response.status_code,
                    content_type=response.headers.get("content-type", "text/plain"),
                    body=response.content,
                )
                return
            await route.fulfill(status=204, body="")

        await page.route("**/*", serve_dashboard)
        await page.goto("http://dashboard.test/demo", wait_until="domcontentloaded")
        row = page.locator("#events-tbody .activity-row").first
        await row.wait_for(state="visible")
        assert await page.evaluate("window.matchMedia('(max-width: 640px)').matches")
        assert await row.evaluate("element => getComputedStyle(element).flexDirection") == "column"
        assert await page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
    finally:
        closed = True
        if page is not None:
            await page.unroute_all(behavior="ignoreErrors")
        if context is not None:
            await context.close()
        await client.aclose()


@pytest.mark.asyncio(loop_scope="session")
async def test_workspace_tabs_support_arrow_keys_and_health_shortcuts(dashboard_page: Page) -> None:
    """Arrow keys switch tabs, and health controls open their linked workspace."""
    page = dashboard_page
    operations = page.locator("#tab-operations")
    await operations.focus()
    await page.keyboard.press("ArrowRight")
    assert await page.locator("#tab-watch-lists").get_attribute("aria-selected") == "true"
    assert await page.locator("#view-watch-lists").is_visible()

    await page.locator("#tab-operations").focus()
    await page.keyboard.press("End")
    assert await page.locator("#tab-diagnostics").get_attribute("aria-selected") == "true"

    await page.locator(".health-pill-action").filter(has_text="Queue").click()
    assert await page.locator("#tab-operations").get_attribute("aria-selected") == "true"
    assert await page.locator("#view-operations").is_visible()


@pytest.mark.asyncio(loop_scope="session")
async def test_automation_workspace_saves_rules_and_previews_sample_events(
    admin_dashboard_page: Page, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runtime
) -> None:
    """Admins can draft, save, and evaluate ordered event rules in the workspace."""
    monkeypatch.setattr(runtime, "automation_rules_mgr", AutomationRulesManager(tmp_path / "automation-rules.json"))
    page = admin_dashboard_page
    await page.locator("#tab-automation").click()
    await page.locator("#automation-rules-status").wait_for(state="visible")
    await page.locator("#automation-rule-name").fill("Kids movie hold")
    await page.locator("#automation-rule-priority").fill("10")
    await page.locator("#automation-rule-action").select_option("suppress")
    await page.locator("#automation-rule-servers").fill("plex")
    await page.locator("#automation-rule-libraries").fill("Kids")
    await page.locator("#automation-rule-media-types").fill("movie")
    await page.locator("#automation-rules-card details summary").click()
    await page.locator("#automation-sample-server").fill("plex")
    await page.locator("#automation-sample-library").fill("Kids")
    await page.locator("#automation-rules-card button").filter(has_text="Add rule").click()
    assert "Kids movie hold" in await page.locator("#automation-rules-list").inner_text()
    await page.locator("#automation-rules-card button").filter(has_text="Preview unsaved rules").click()
    await page.wait_for_function(
        "document.querySelector('#automation-rules-preview-result').textContent.includes('suppress')"
    )
    await page.locator("#automation-rules-card button").filter(has_text="Save rules").click()
    await page.wait_for_function("document.querySelector('#automation-rules-status').textContent.includes('saved')")
    await page.locator("#automation-rules-card button").filter(has_text="Evaluate saved rules").click()
    await page.wait_for_function(
        "document.querySelector('#automation-rules-preview-result').textContent.includes('suppress')"
    )


@pytest.mark.asyncio(loop_scope="session")
async def test_plex_authorization_restart_reuses_controls(admin_dashboard_page: Page) -> None:
    page = admin_dashboard_page
    await page.route(
        "**/api/account/me",
        lambda route: route.fulfill(json={"username": "viewer", "role": "member", "source": "local_account"}),
    )
    await page.route("**/api/account/media-bindings", lambda route: route.fulfill(json={"bindings": []}))
    starts = 0

    async def start_authorization(route: Route) -> None:
        nonlocal starts
        starts += 1
        await route.fulfill(json={"authorization_url": f"https://app.plex.tv/auth#request-{starts}"})

    await page.route("**/api/account/media-bindings/plex/pin", start_authorization)
    await page.route(
        "**/api/account/media-bindings/plex/complete", lambda route: route.fulfill(json={"status": "pending"})
    )
    await page.evaluate("openAccountModal()")
    dialog = page.get_by_role("dialog", name="My account")
    start = dialog.get_by_role("button", name="Start Plex authorization")
    link = dialog.get_by_role("link", name="Authorize with Plex")
    finish = dialog.get_by_role("button", name="I authorized Plex")
    await start.click()
    await link.wait_for()
    assert await link.get_attribute("href") == "https://app.plex.tv/auth#request-1"
    await start.click()
    await page.wait_for_function("document.querySelector('#account-modal a[href$=\"request-2\"]') !== null")
    assert await link.count() == await finish.count() == 1
    await finish.click()
    await page.wait_for_function(
        "document.querySelector('#account-modal-status').textContent.includes('has not finished authorization')"
    )


@pytest.mark.asyncio(loop_scope="session")
async def test_dashboard_clears_progress_for_unmeasured_plex_item(admin_dashboard_page: Page, runtime, monkeypatch):
    page = admin_dashboard_page
    monkeypatch.setattr(runtime.playback_mgr, "_clock", lambda: 1_000_000.0)
    movie = ParsedMedia(
        event="media.play",
        username="viewer",
        media_type="movie",
        title="Measured movie",
        rating_key="fixture-measured-item",
        duration_ms=3_600_000,
        view_offset_ms=1_260_000,
        progress=35.0,
    )
    runtime.playback_mgr.update_playback(movie)
    await page.reload(wait_until="domcontentloaded")
    progress = page.locator("#stream-progress-text")
    threshold = page.locator("#stream-threshold-status")
    track = page.locator("#stream-progress-track")
    await expect(progress).to_contain_text("35.0%")
    await expect(threshold).to_contain_text("55 percentage points remaining")

    await page.set_viewport_size({"width": 390, "height": 844})
    replacement = movie.model_copy(
        update={"title": "Next movie", "rating_key": "fixture-next-item", "view_offset_ms": None, "progress": 0.0}
    )
    runtime.playback_mgr.update_playback(replacement)
    await page.evaluate("fetchPlayback()")
    await expect(progress).to_have_text("Progress unavailable")
    await expect(threshold).to_be_empty()
    await expect(track).to_be_hidden()

    await page.reload(wait_until="domcontentloaded")
    await expect(progress).to_have_text("Progress unavailable")
    await expect(threshold).to_be_empty()

    runtime.playback_mgr.update_playback(replacement.model_copy(update={"view_offset_ms": 0}))
    await page.evaluate("fetchPlayback()")
    await expect(progress).to_contain_text("0.0%")
    await expect(threshold).to_contain_text("90 percentage points remaining")
    await expect(track).to_be_visible()


@pytest.mark.asyncio(loop_scope="session")
async def test_dashboard_shows_reported_playback_at_stop(admin_dashboard_page: Page, runtime):
    page = admin_dashboard_page
    progress = page.locator("#stream-progress-text")
    badge = page.locator("#stream-state-badge")
    track = page.locator("#stream-progress-track")
    threshold = page.locator("#stream-threshold-status")
    movie = ParsedMedia(
        event="media.play",
        username="viewer",
        media_type="movie",
        title="Partial viewing",
        rating_key="fixture-partial-item",
        duration_ms=3_600_000,
        view_offset_ms=900_000,
        progress=25.0,
    )
    runtime.playback_mgr.update_playback(movie)
    await page.evaluate("fetchPlayback()")
    await expect(threshold).to_contain_text("percentage points remaining")
    runtime.playback_mgr.stop_playback(
        movie.model_copy(update={"event": "media.stop", "view_offset_ms": 1_260_000, "progress": 35.0})
    )
    await page.evaluate("fetchPlayback()")
    await expect(badge).to_have_text("Playback Ended")
    await expect(progress).to_have_text("35.0%")
    await expect(track).to_be_visible()
    await expect(threshold).to_be_empty()

    await page.reload(wait_until="domcontentloaded")
    await expect(progress).to_have_text("35.0%")

    unknown = movie.model_copy(
        update={
            "title": "Unmeasured viewing",
            "rating_key": "fixture-unmeasured-item",
            "view_offset_ms": None,
            "progress": 0.0,
        }
    )
    runtime.playback_mgr.update_playback(unknown)
    runtime.playback_mgr.stop_playback(unknown.model_copy(update={"event": "media.stop"}))
    await page.evaluate("fetchPlayback()")
    await expect(progress).to_have_text("Progress unavailable")
    await expect(track).to_be_hidden()
    await page.reload(wait_until="domcontentloaded")
    await expect(progress).to_have_text("Progress unavailable")
    await expect(track).to_be_hidden()


@pytest.mark.asyncio(loop_scope="session")
async def test_dashboard_labels_estimated_threshold_and_stale_progress(
    admin_dashboard_page: Page, runtime, monkeypatch
):
    page = admin_dashboard_page
    now = 1_000_000.0
    monkeypatch.setattr(runtime.playback_mgr, "_clock", lambda: now)
    await page.set_viewport_size({"width": 390, "height": 844})
    movie = ParsedMedia(
        event="media.play",
        username="viewer",
        media_type="movie",
        title="Estimate fixture",
        rating_key="fixture-estimate",
        duration_ms=3_600_000,
        view_offset_ms=3_204_000,
        progress=89.0,
    )
    runtime.playback_mgr.update_playback(movie)
    await page.evaluate("fetchPlayback()")
    progress = page.locator("#stream-progress-text")
    threshold = page.locator("#stream-threshold-status")
    await expect(progress).to_contain_text("89.0%")
    await expect(threshold).to_contain_text("to threshold")

    now += 72
    await page.evaluate("fetchPlayback()")
    await expect(progress).to_contain_text("Estimated 91.0%")
    await expect(threshold).to_have_text("Threshold: 90% · reached by estimate")

    now += 49
    await page.reload(wait_until="domcontentloaded")
    await expect(progress).to_contain_text("Stale estimate")
    await expect(progress).not_to_contain_text("m left")
    await expect(threshold).to_have_text("Threshold: 90% · awaiting a fresh measurement")

    paused = movie.model_copy(update={"event": "media.pause", "view_offset_ms": 1_512_000, "progress": 42.0})
    runtime.playback_mgr.update_playback(paused, state="paused")
    await page.evaluate("fetchPlayback()")
    await expect(progress).to_have_text("42.0% • 35m left (paused)")
    await expect(threshold).to_have_text("Threshold: 90% · 48 percentage points remaining")

    resumed = movie.model_copy(update={"event": "media.resume", "view_offset_ms": 3_276_000, "progress": 91.0})
    runtime.playback_mgr.update_playback(resumed)
    now += 36
    await page.evaluate("fetchPlayback()")
    await expect(progress).to_contain_text("Estimated 92.0%")
    await expect(threshold).to_have_text("Threshold: 90% · 0 percentage points remaining")


@pytest.mark.asyncio(loop_scope="session")
async def test_render_playback_tolerates_missing_optional_progress_elements(admin_dashboard_page: Page):
    page = admin_dashboard_page
    await page.evaluate("""() => {
        const card = document.getElementById('active-playback-card');
        delete card.dataset.movieThreshold;
        delete card.dataset.episodeThreshold;
        document.getElementById('stream-progress-track')?.remove();
        document.getElementById('stream-threshold-status')?.remove();
        renderPlayback({
            active_sessions: [{
                title: 'Demo Stream',
                username: 'viewer',
                state: 'playing',
                progress: 45.0,
                media_type: 'movie',
                duration_ms: 3600000,
                observed_offset_ms: 1620000,
                progress_available: true,
            }],
            recently_finished: null,
        });
    }""")
    await expect(page.locator("#stream-progress-text")).to_have_text("45.0%")
    await page.reload(wait_until="domcontentloaded")


@pytest.mark.asyncio(loop_scope="session")
async def test_incognito_pause_and_resume_on_mobile(admin_dashboard_page: Page, runtime) -> None:
    """Exercise the real dashboard controls and API from a narrow viewport."""
    page = admin_dashboard_page
    runtime.playback_mgr.update_playback(
        ParsedMedia(event="media.play", username="viewer", media_type="movie", title="Visible before pause")
    )
    await page.evaluate("fetchPlayback()")
    playback_card = page.locator("#active-playback-card")
    await playback_card.wait_for(state="visible")
    await page.set_viewport_size({"width": 320, "height": 740})
    opener = page.locator("#incognito-status-button")
    await opener.click()
    dialog = page.get_by_role("dialog", name="Incognito", exact=True)
    await dialog.wait_for(state="visible")
    bounds = await dialog.bounding_box()
    assert bounds is not None
    assert bounds["x"] >= 0 and bounds["x"] + bounds["width"] <= 320
    await page.wait_for_function(
        "document.querySelector('#incognito-disable-button').disabled && "
        "!document.querySelector('#incognito-enable-button').disabled"
    )
    close = dialog.get_by_role("button", name="Close Incognito controls")
    await close.focus()
    await page.keyboard.press("Shift+Tab")
    pause = dialog.get_by_role("button", name="Pause tracking")
    assert await pause.evaluate("element => element === document.activeElement")

    await dialog.get_by_label("Pause duration").select_option("indefinite")

    async def proxy_error(route: Route) -> None:
        await route.fulfill(status=502, content_type="text/html", body="<html>Bad Gateway</html>")

    await page.route("**/api/incognito/enable", proxy_error)
    await pause.click()
    await page.wait_for_function(
        "document.querySelector('#incognito-message').textContent === 'Could not update Incognito status (HTTP 502).'"
    )
    assert await playback_card.is_visible()
    await page.unroute("**/api/incognito/enable", proxy_error)

    release = asyncio.Event()
    requests = 0

    async def delay_pause(route: Route) -> None:
        nonlocal requests
        requests += 1
        await release.wait()
        await route.fallback()

    await page.route("**/api/incognito/enable", delay_pause)
    try:
        async with page.expect_request("**/api/incognito/enable"):
            await pause.click()
        assert await pause.is_disabled()
        assert await dialog.get_by_role("button", name="Resume tracking").is_disabled()
        await page.evaluate("enableIncognitoPause()")
    finally:
        release.set()
    await page.wait_for_function(
        "document.querySelector('#incognito-current-status').textContent.includes('active until resumed')"
    )
    assert "Until resumed" in await opener.inner_text()
    await playback_card.wait_for(state="hidden", timeout=4000)
    assert requests == 1
    await dialog.get_by_role("button", name="Resume tracking").click()
    await page.wait_for_function(
        "document.querySelector('#incognito-current-status').textContent === 'Global tracking is active.'"
    )
    await close.focus()
    await page.keyboard.press("Escape")
    await dialog.wait_for(state="hidden")
    await page.wait_for_function("document.activeElement === document.querySelector('#incognito-status-button')")


@pytest.mark.asyncio(loop_scope="session")
async def test_member_can_resume_incognito_after_unlinking_last_profile(
    admin_dashboard_page: Page, runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = admin_dashboard_page
    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "fixture-member-incognito-secret")
    monkeypatch.setattr(runtime.Config, "ALLOW_OPEN_ADMIN", False)
    auth = runtime.dashboard_auth_mgr
    auth.create_account("personal-member", "synthetic-password")
    auth.bind_media_account("personal-member", "jellyfin", "fixture-server", "fixture-user")
    session = auth.authenticate("personal-member", "synthetic-password")
    assert session is not None
    await page.set_extra_http_headers({})
    await page.context.add_cookies(
        [
            {
                "name": "dashboard_session",
                "value": session.session_token,
                "url": "http://dashboard.test",
                "httpOnly": True,
            },
            {"name": "csrf_token", "value": session.csrf_token, "url": "http://dashboard.test"},
        ]
    )
    await page.reload(wait_until="networkidle")
    opener = page.locator("#incognito-status-button")
    await opener.wait_for(state="visible")
    await opener.click()
    dialog = page.get_by_role("dialog", name="Personal Incognito", exact=True)
    await dialog.get_by_label("Pause duration").select_option("indefinite")
    pause = dialog.get_by_role("button", name="Pause tracking")
    resume = dialog.get_by_role("button", name="Resume tracking")
    async with page.expect_response("**/api/incognito/personal/enable") as activated:
        await pause.click()
    assert (await activated.value).ok
    await dialog.get_by_text("Personal Incognito is active until resumed.", exact=True).wait_for()
    assert runtime.incognito_mgr.global_status().pause is None

    assert await page.evaluate(
        "async () => (await apiFetch('/api/account/media-bindings/jellyfin', {method: 'DELETE'})).ok"
    )
    await dialog.get_by_role("button", name="Close Incognito controls").click()
    async with page.expect_response("**/api/incognito/personal/status") as unbound:
        await opener.click()
    unbound_status = await unbound.value
    assert (await unbound_status.json())["binding_required"] is True
    async with page.expect_response("**/api/incognito/personal/disable") as resumed:
        await resume.click()
    assert (await resumed.value).ok
    await dialog.get_by_text("Link a verified media-server profile in My account", exact=False).wait_for()
    assert await pause.is_disabled()
    assert await resume.is_disabled()
    assert not runtime.incognito_mgr.active_pauses("personal-member")


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("refresh_method", ["poll", "stale-skip"])
async def test_admin_can_skip_eligible_playback_during_another_members_pause(
    admin_dashboard_page: Page, runtime, refresh_method: str
) -> None:
    page = admin_dashboard_page
    auth = runtime.dashboard_auth_mgr
    auth.create_account("eligible-member", "synthetic-password")
    auth.bind_media_account("eligible-member", "jellyfin", "fixture-server", "fixture-user")
    runtime.incognito_mgr.activate_pause("personal", "other-member")
    media = ParsedMedia(
        event="media.play",
        username="eligible-member",
        title="Eligible playback",
        media_type="movie",
        server_type="jellyfin",
        rating_key="fixture-item",
        raw_payload={"ServerId": "fixture-server", "UserId": "fixture-user", "PlaySessionId": "fixture-session"},
    )
    context = saved_observation_context(media, source_facts_from_media(media))
    assert runtime.incognito_mgr.allows_operation(context)
    runtime.playback_mgr.update_playback(media)

    await page.clock.install()
    await page.reload(wait_until="networkidle")
    opener = page.locator("#incognito-status-button")
    await opener.filter(has_text="Incognito · Some viewing held").wait_for(state="visible")
    await opener.click()
    await page.get_by_text("Some viewing is held while global tracking is active.", exact=True).wait_for()
    skip = page.get_by_role("button", name="Skip this session")
    await skip.wait_for(state="visible")
    picker = page.get_by_label("Active playback", exact=True)
    await picker.locator("option").filter(has_text="Eligible playback").wait_for(state="attached")
    runtime.playback_mgr.stop_playback(media)
    replacement = media.model_copy(
        update={
            "title": "Replacement playback",
            "raw_payload": {**media.raw_payload, "PlaySessionId": "replacement-session"},
        }
    )
    replacement_context = saved_observation_context(replacement, source_facts_from_media(replacement))
    assert runtime.incognito_mgr.allows_operation(replacement_context)
    runtime.playback_mgr.update_playback(replacement)
    if refresh_method == "poll":
        await page.clock.fast_forward(30_000)
    else:
        async with page.expect_response("**/api/incognito/skip-session") as stale:
            await skip.click()
        assert (await stale.value).status == 409
        await page.get_by_text("That playback is no longer available to skip.", exact=False).wait_for()
        assert runtime.incognito_mgr.allows_operation(replacement_context)
    replacement_option = picker.locator("option").filter(has_text="Replacement playback")
    await replacement_option.wait_for(state="attached")
    assert await picker.input_value() == ""
    assert await skip.is_disabled()
    await picker.select_option(value=await replacement_option.get_attribute("value"))
    await skip.click()
    await page.get_by_text("This session is private. Tracker writes already sent may still complete.").wait_for()
    assert runtime.incognito_mgr.allows_operation(context)
    assert not runtime.incognito_mgr.allows_operation(replacement_context)


@pytest.mark.asyncio(loop_scope="session")
async def test_incognito_recovery_keeps_restore_hold_visible_after_resume(admin_dashboard_page: Page, runtime) -> None:
    page = admin_dashboard_page
    runtime.incognito_mgr.activate_pause("global")
    runtime.incognito_mgr.mark_restore_incomplete()
    await page.locator("#tab-diagnostics").click()
    check = page.locator('#recovery-checks-list .recovery-check[data-check-id="incognito"]')
    await check.get_by_role("button", name="Open Incognito").click()

    dialog = page.get_by_role("dialog", name="Incognito", exact=True)
    resume = dialog.get_by_role("button", name="Resume tracking")
    await resume.click()
    await page.wait_for_function(
        "document.querySelector('#incognito-message').textContent.includes('Viewing writes are still held')"
    )
    assert (
        "restored protection coverage is incomplete" in await dialog.locator("#incognito-current-status").inner_text()
    )
    assert "Viewing held" in await page.locator("#incognito-status-button").inner_text()
    assert await resume.is_disabled()
    assert await dialog.get_by_role("button", name="Pause tracking").is_enabled()


@pytest.mark.asyncio(loop_scope="session")
async def test_webhook_inspector_revalidates_a_cached_payload_before_opening(admin_dashboard_page: Page) -> None:
    page = admin_dashboard_page
    available = True
    calls = 0

    async def serve_inspector(route: Route) -> None:
        nonlocal calls
        calls += 1
        entries = (
            [
                {
                    "id": "wh_fixture",
                    "source": "jellyfin",
                    "event": "PlaybackStart",
                    "media_title": "Previously visible fixture",
                    "payload": {"title": "Previously visible fixture"},
                }
            ]
            if available
            else []
        )
        await route.fulfill(json={"webhooks": entries})

    await page.route("**/api/debug/webhooks", serve_inspector)
    await page.evaluate("openWebhookDebuggerModal()")
    view_payload = page.get_by_role("button", name="View Payload")
    await view_payload.wait_for(state="visible")
    available = False
    await view_payload.click()
    await page.get_by_text("No webhook events to show.", exact=True).wait_for(state="visible")
    assert calls == 2
    assert "Previously visible fixture" not in await page.locator("#webhook-debugger-list").inner_text()
    assert await page.locator("#payload-viewer-wh_fixture").count() == 0


@pytest.mark.asyncio(loop_scope="session")
async def test_webhook_inspector_transfers_retained_payload_to_simulator(admin_dashboard_page: Page) -> None:
    page = admin_dashboard_page

    async def serve_inspector(route: Route) -> None:
        await route.fulfill(
            json={
                "webhooks": [
                    {
                        "id": "wh_large",
                        "media_title": "Oversized fixture",
                        "payload": {"_truncated": True, "reason": "Payload exceeded the diagnostic capture limit"},
                        "payload_truncated": True,
                    },
                    {
                        "id": "wh_retained",
                        "source": "plex",
                        "media_title": "Fixture movie",
                        "payload": {"Metadata": {"title": "Fixture movie", "type": "movie"}},
                    },
                ]
            }
        )

    await page.route("**/api/debug/webhooks", serve_inspector)
    await page.evaluate("openWebhookDebuggerModal()")
    truncated = page.locator(".debug-webhook-card", has_text="Oversized fixture")
    await truncated.get_by_role("button", name="View Payload").wait_for(state="visible")
    assert await truncated.get_by_role("button", name="Test Payload").count() == 0
    await truncated.get_by_role("button", name="View Payload").click()
    await truncated.get_by_text("Payload exceeded the diagnostic capture limit", exact=False).wait_for(state="visible")
    retained = page.locator(".debug-webhook-card", has_text="Fixture movie")
    await retained.get_by_role("button", name="Test Payload").click()
    modal = page.locator("#test-modal")
    await modal.wait_for(state="visible")
    assert await modal.locator("#test-title-input").input_value() == "Fixture movie"
    assert await modal.locator("#test-type-select").input_value() == "movie"
    assert await modal.locator("#test-show-row").is_hidden()


@pytest.mark.asyncio(loop_scope="session")
async def test_settings_modal_traps_and_returns_keyboard_focus(dashboard_page: Page) -> None:
    """Keep keyboard focus in settings while open and restore its opener on close."""
    page = dashboard_page
    opener = page.locator('button[onclick="openSettingsModal()"]')
    await opener.click()

    dialog = page.locator("#settings-modal .settings-hub-dialog")
    await dialog.wait_for(state="visible")
    assert await dialog.get_attribute("aria-modal") == "true"
    labelled_by = await dialog.get_attribute("aria-labelledby")
    assert labelled_by and await page.locator(f"#{labelled_by}").count() == 1

    focusable = dialog.locator(
        "a[href], button:not([disabled]), input:not([disabled]), "
        "select:not([disabled]), textarea:not([disabled]), details > summary:first-of-type, "
        '[tabindex]:not([tabindex="-1"])'
    )
    visible_focusable_indices = await focusable.evaluate_all(
        "elements => elements.flatMap((element, index) => "
        "element.getClientRects().length && !element.closest('[hidden]') ? [index] : [])"
    )
    assert visible_focusable_indices
    first = focusable.nth(visible_focusable_indices[0])
    first_handle = await first.element_handle()
    assert first_handle is not None
    await page.wait_for_function("element => element === document.activeElement", arg=first_handle)
    await page.keyboard.press("Shift+Tab")
    wrap_state = await dialog.evaluate(
        """dialog => {
            const candidates = Array.from(dialog.querySelectorAll(
                'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), '
                    + 'textarea:not([disabled]), details > summary:first-of-type, [tabindex]:not([tabindex="-1"])'))
                .filter(element => element.getClientRects().length && !element.closest('[hidden]'));
            return {activeIsLast: candidates.at(-1) === document.activeElement,
                activeId: document.activeElement?.id, lastId: candidates.at(-1)?.id};
        }"""
    )
    assert wrap_state["activeIsLast"], wrap_state

    await page.keyboard.press("Escape")
    await page.wait_for_function("getComputedStyle(document.querySelector('#settings-modal')).display === 'none'")
    await page.wait_for_function(
        "document.activeElement === document.querySelector('button[onclick=\"openSettingsModal()\"]')"
    )
    assert await opener.evaluate("element => element === document.activeElement")


@pytest.mark.asyncio(loop_scope="session")
async def test_settings_modal_fits_short_landscape_viewport(dashboard_page: Page) -> None:
    """The settings content remains within a short phone viewport."""
    page = dashboard_page
    await page.set_viewport_size({"width": 568, "height": 360})
    await page.locator('button[onclick="openSettingsModal()"]').click()
    dialog = page.locator("#settings-modal .settings-hub-dialog")
    await dialog.wait_for(state="visible")
    bounds = await dialog.bounding_box()
    assert bounds is not None
    assert bounds["y"] >= 0
    assert bounds["y"] + bounds["height"] <= 360
    assert await page.locator("#settings-modal .settings-hub-content").evaluate(
        "element => element.scrollHeight >= element.clientHeight"
    )


@pytest.mark.parametrize("width", [320, 360, 390])
@pytest.mark.asyncio(loop_scope="session")
async def test_settings_footer_stays_within_narrow_mobile_viewport(dashboard_page: Page, width: int) -> None:
    """Keep settings guidance and save controls visible without horizontal overflow."""
    page = dashboard_page
    await page.set_viewport_size({"width": width, "height": 800})
    await page.locator('button[onclick="openSettingsModal()"]').click()

    dialog = page.locator("#settings-modal .settings-hub-dialog")
    footer = page.locator("#settings-modal .settings-hub-footer")
    await dialog.wait_for(state="visible")
    await footer.wait_for(state="visible")
    assert await footer.evaluate("element => element.parentElement.classList.contains('settings-hub-dialog')"), (
        "the settings footer must remain inside the dialog"
    )
    nav_tabs = page.locator("#settings-nav-tabs")
    nav = await nav_tabs.evaluate("element => ({clientWidth: element.clientWidth, scrollWidth: element.scrollWidth})")
    assert nav["scrollWidth"] > nav["clientWidth"], "mobile settings tabs should scroll horizontally"
    tab_tops = await nav_tabs.locator(".settings-nav-tab").evaluate_all(
        "elements => elements.map(element => element.getBoundingClientRect().top)"
    )
    assert len(set(tab_tops)) == 1, "mobile settings tabs should stay on one row"

    content_height = await page.locator("#settings-modal .settings-hub-content").evaluate(
        "element => element.clientHeight"
    )
    assert content_height >= 180, f"settings content area is too short at {width}px: {content_height}px"

    close_button = footer.locator('button[onclick="closeSettingsModal()"]')
    save_button = footer.locator("#settings-save-all-btn")
    close_bounds = await close_button.bounding_box()
    save_bounds = await save_button.bounding_box()
    assert close_bounds and save_bounds
    assert abs(close_bounds["y"] - save_bounds["y"]) <= 1, "mobile footer actions should share a row"

    for name, locator in (
        ("dialog", dialog),
        ("footer", footer),
        ("hint", footer.locator(".settings-save-hint")),
        ("buttons", footer.locator("button")),
    ):
        for bounds in await locator.evaluate_all(
            "elements => elements.map(element => { const r = element.getBoundingClientRect(); "
            "return {left: r.left, right: r.right, width: r.width}; })"
        ):
            assert bounds["left"] >= -1, f"{name} starts outside viewport at {width}px: {bounds}"
            assert bounds["right"] <= width + 1, f"{name} overflows viewport at {width}px: {bounds}"

    assert await footer.evaluate("element => element.scrollWidth <= element.clientWidth + 1")
    assert await page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")


@pytest.mark.asyncio(loop_scope="session")
async def test_notification_routes_render_as_cards_without_template_syntax(dashboard_page: Page) -> None:
    """Render each notification route in the composed dashboard and keep controls usable."""
    page = dashboard_page
    await page.set_viewport_size({"width": 390, "height": 844})
    await page.locator('button[onclick="openSettingsModal()"]').click()
    await page.locator("#settings-tab-btn-notifications").click()

    routes = page.locator("#settings-notification-routes .notification-route-card")
    await routes.first.wait_for(state="visible")
    assert await routes.count() == 9
    assert await page.locator("#settings-notification-routes").inner_text() != ""
    assert "{%" not in await page.locator("#settings-panel-notifications").inner_text()
    assert await page.locator("#settings-notification-routes .notification-route-profiles").count() == 7
    assert await page.locator("#settings-notif-route-scrobble-destinations option").count() == 6
    assert await routes.first.evaluate("element => element.getBoundingClientRect().width > 0")


@pytest.mark.asyncio(loop_scope="session")
async def test_unavailable_playback_artwork_shows_placeholder(dashboard_page: Page) -> None:
    """A failed poster request should leave the deliberate fallback visible."""
    page = dashboard_page
    image = page.locator("#stream-poster-img")
    fallback = page.locator("#stream-poster-fallback")
    await expect(fallback).to_be_visible()
    assert await image.is_hidden()


@pytest.mark.asyncio(loop_scope="session")
async def test_appearance_text_scale_and_card_visibility_persist_in_browser(dashboard_page: Page) -> None:
    """Apply text scaling without page zoom and persist per-browser visibility toggles."""
    page = dashboard_page
    await page.locator('button[onclick="openSettingsModal()"]').click()
    await page.locator("#settings-tab-btn-appearance").click()
    heading = page.locator("#card-activity .activity-header h3")
    await heading.wait_for(state="visible")
    default_size = await heading.evaluate("element => parseFloat(getComputedStyle(element).fontSize)")

    await page.locator('[data-text-size="large"]').click()
    large_size = await heading.evaluate("element => parseFloat(getComputedStyle(element).fontSize)")
    assert large_size > default_size
    assert await page.evaluate("getComputedStyle(document.body).zoom") == "1"
    assert await page.evaluate("localStorage.getItem('omniscrobble_text_size')") == "large"

    first_toggle = page.locator("#settings-card-visibility-grid .appearance-visibility-switch input").first
    card_id = await first_toggle.evaluate(
        "element => element.getAttribute('onchange').match(/setCardVisibility\\('([^']+)'/)[1]"
    )
    await first_toggle.locator("xpath=..").click()
    assert await first_toggle.is_checked() is False
    assert card_id in await page.evaluate("localStorage.getItem('omniscrobble_hidden_cards')")
    await page.reload(wait_until="domcontentloaded")
    await page.locator("#workspace-nav").wait_for(state="visible")
    await page.locator('button[onclick="openSettingsModal()"]').click()
    await page.locator("#settings-tab-btn-appearance").click()
    reloaded_toggle = page.locator("#settings-card-visibility-grid .appearance-visibility-switch input").first
    await reloaded_toggle.wait_for(state="visible")
    assert await reloaded_toggle.is_checked() is False
    assert await page.locator("html").evaluate("element => element.classList.contains('text-size-large')")


@pytest.mark.asyncio(loop_scope="session")
async def test_webhook_empty_filter_updates_visible_count(dashboard_page: Page) -> None:
    """Show zero matching events rather than leaving the prior visible count behind."""
    page = dashboard_page
    await page.evaluate("""() => {
        currentDebugWebhooks = [{
            id: 'example', source: 'plex', status: 'processed', media_title: 'Movie', event: 'media.play',
        }];
        renderDebugWebhooksList([]);
    }""")

    assert await page.locator("#webhook-debugger-visible-count").inner_text() == "0 shown"
    assert "No webhook events match these filters." in await page.locator("#webhook-debugger-list").inner_text()


@pytest.mark.asyncio(loop_scope="session")
async def test_activity_details_panel_has_clear_gap_below_event_row(dashboard_page: Page) -> None:
    """Keep the expanded activity details panel visually separate from its event row."""
    page = dashboard_page
    await page.evaluate("""() => {
        const tbody = document.querySelector('#events-tbody');
        tbody.replaceChildren();
        const event = document.createElement('tr');
        event.className = 'activity-row';
        event.innerHTML = '<td colspan="7">Sample event row</td>';
        const details = document.createElement('tr');
        details.className = 'activity-details-row';
        details.innerHTML = '<td colspan="7"><div class="activity-details-panel">Expanded details</div></td>';
        tbody.append(event, details);
    }""")

    spacing = await page.evaluate("""() => {
        const event = document.querySelector('#events-tbody .activity-row').getBoundingClientRect();
        const panel = document.querySelector('#events-tbody .activity-details-panel').getBoundingClientRect();
        return panel.top - event.bottom;
    }""")
    assert spacing >= 7, f"expanded details panel is too close to event row: {spacing}px"


@pytest.mark.asyncio(loop_scope="session")
async def test_trakt_auth_page_sends_csrf_header_for_start_and_poll(browser: Browser, runtime) -> None:
    """The browser auth flow includes the CSRF header required by admin cookies."""
    csrf_token = "playwright-csrf-token"
    context = None
    page = None
    closed = False
    try:
        context = await browser.new_context(viewport={"width": 390, "height": 844})
        page = await context.new_page()
        await context.add_cookies(
            [
                {"name": "csrf_token", "value": csrf_token, "url": "http://auth.test"},
            ]
        )
        observed_headers: dict[str, str] = {}
        poll_request_seen = asyncio.Event()

        async def serve_auth(route: Route) -> None:
            if closed:
                return
            request = route.request
            parsed = urlparse(request.url)
            headers = {
                "x-csrf-token": request.headers.get("x-csrf-token", ""),
            }
            if parsed.path == "/auth":
                auth_html = (
                    runtime.AUTH_HTML.replace("{{PAGE_TITLE}}", "Link Trakt Account")
                    .replace("{{H1_TEXT}}", "Link Trakt Account")
                    .replace(
                        "{{P_DESC}}",
                        "Authorize this scrobbler to record playback and sync history with your Trakt profile.",
                    )
                    .replace("{{ALREADY_CONNECTED_BANNER}}", "")
                    .replace("{{TARGET_UNAME}}", "")
                )
                await route.fulfill(status=200, content_type="text/html", body=auth_html)
                return
            elif parsed.path == "/api/auth/start":
                observed_headers[parsed.path] = headers["x-csrf-token"]
                await route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=(
                        '{"device_code":"test-device-code","user_code":"ABCD1234",'
                        '"verification_url":"https://trakt.tv/activate","expires_in":600,"interval":1}'
                    ),
                )
                return
            elif parsed.path == "/api/auth/poll":
                observed_headers[parsed.path] = headers["x-csrf-token"]
                poll_request_seen.set()
                await route.fulfill(status=200, content_type="application/json", body='{"status":"pending"}')
                return
            else:
                await route.fulfill(status=204, body="")
                return

        await page.route("**/*", serve_auth)
        await page.goto("http://auth.test/auth", wait_until="domcontentloaded")
        await page.get_by_text("ABCD1234").wait_for(state="visible")
        await asyncio.wait_for(poll_request_seen.wait(), timeout=7)
        assert observed_headers["/api/auth/start"] == csrf_token
        assert observed_headers["/api/auth/poll"] == csrf_token
    finally:
        closed = True
        if page is not None:
            await page.unroute_all(behavior="ignoreErrors")
        if context is not None:
            await context.close()


@pytest.mark.asyncio(loop_scope="session")
async def test_activity_filters_search_and_setup_checklist(dashboard_page: Page) -> None:
    """Activity filters narrow visible results and setup links open the right workspace."""
    page = dashboard_page
    checklist = page.locator("#setup-checklist")
    assert await checklist.locator("li").count() == 3
    assert await page.locator("#setup-checklist-progress").inner_text() == "3 of 3 complete"
    assert await checklist.is_hidden()
    await page.locator("#activity-search").fill("not-a-real-title")
    assert await page.locator("#events-tbody .activity-row").count() == 0
    await page.locator("#activity-search").fill("")
    await page.locator(".activity-filter-chip[onclick*=\"setActivityFilter('status', 'failed'\"]").click()
    assert (
        await page.locator(".activity-filter-chip[onclick*=\"setActivityFilter('status', 'failed'\"]").get_attribute(
            "aria-pressed"
        )
        == "true"
    )

    await page.wait_for_function("Array.isArray(allEvents) && allEvents.length > 0")
    await page.evaluate("""() => {
        document.querySelector('.system-token-health')?.classList.remove('is-healthy');
        const item = Array.from(document.querySelectorAll('#hub-trackers-grid .hub-tracker-item'))
            .find(candidate => !/Trakt/i.test(candidate.firstElementChild?.textContent || ''));
        const badge = item?.querySelector(':scope > div:last-child > span:first-child');
        if (!badge) throw new Error('Expected a non-Trakt tracker status badge');
        badge.textContent = '● Active';
        updateSetupChecklist();
    }""")
    assert "is-complete" in (await page.locator('[data-setup-step="tracker"]').get_attribute("class"))

    await page.evaluate("""() => {
        allEvents = [];
        renderRows(allEvents);
    }""")
    assert await page.locator("#setup-checklist-progress").inner_text() == "2 of 3 complete"
    assert await checklist.is_visible()
    await page.evaluate("""() => {
        allEvents.push({
            timestamp: '2099-01-01T00:00:00Z', title: 'First successful scrobble',
            action: 'mark_watched', result_status: 'ok', type: 'movie', user: 'demo', server: 'plex',
        });
        renderRows(allEvents);
    }""")
    assert await page.locator("#setup-checklist-progress").inner_text() == "3 of 3 complete"
    assert await checklist.is_hidden()


@pytest.mark.asyncio(loop_scope="session")
async def test_sync_detail_shows_destination_reason_and_attempt_history(admin_dashboard_page: Page) -> None:
    """The activity detail panel presents the persisted destination outcome in the browser."""
    page = admin_dashboard_page
    await page.wait_for_function("Array.isArray(allEvents)")
    await page.evaluate("""() => {
        allEvents = [{
            event_id: 'browser-sync-detail', operation_id: 'browser-sync-detail',
            timestamp: '2099-01-01T00:00:00Z', title: 'Sync detail fixture',
            action: 'mark_watched', result_status: 'partial', type: 'movie', user: 'demo', server: 'plex',
            event: 'media.scrobble', tracker_delivery: {trakt: 'failed'},
            tracker_delivery_details: {trakt: {
                state: 'failed', category: 'transient', reason: 'Temporary connection timeout', attempts: 2,
                history: [
                    {state: 'queued', category: 'queued', reason: 'Saved for retry'},
                    {state: 'failed', category: 'transient', reason: 'Temporary connection timeout'},
                ],
            }},
        }];
        renderRows(allEvents);
    }""")
    details_button = page.locator('[data-event-detail-toggle="browser-sync-detail"]')
    await details_button.click()
    detail_panel = page.locator("#event-details-browser-sync-detail")
    assert await detail_panel.is_visible()
    panel_text = await detail_panel.inner_text()
    assert "trakt" in panel_text.lower()
    assert "Temporary failure" in panel_text
    assert "Temporary connection timeout" in panel_text
    assert "2 attempts" in panel_text
    assert "Saved for retry" in panel_text


@pytest.mark.asyncio(loop_scope="session")
async def test_guided_diagnostics_renders_checks_and_connection_test(admin_dashboard_page: Page) -> None:
    """The System workspace renders read-only findings and an explicit, stubbed test action."""
    page = admin_dashboard_page
    recovery_requested = asyncio.Event()
    connection_test_requested = asyncio.Event()
    recovery_request_count = 0

    async def stub_recovery(route: Route) -> None:
        nonlocal recovery_request_count
        recovery_request_count += 1
        recovery_requested.set()
        await route.fulfill(
            status=200,
            content_type="application/json",
            body="""{
            "read_only": true,
            "checked_at": "2099-01-01T00:00:00+00:00",
            "checks": [{
                "id": "configuration", "label": "Configuration", "status": "warning",
                "summary": "Review configured integrations.", "next_action": "servers",
                "last_checked": "2099-01-01T00:00:00+00:00", "test_integrations": ["plex"],
                "findings": [{
                    "severity": "warning", "code": "incomplete_notification",
                    "setting": "telegram_bot_token",
                    "message": "Telegram requires both a bot token and a chat ID."
                }],
                "effective_settings": [{"name": "movie threshold", "value": "90%", "source": "runtime settings"}]
            }, {
                "id": "workers", "label": "Background workers", "status": "warning",
                "summary": "One or more required background workers are not running.",
                "next_action": "logs", "last_checked": "2099-01-01T00:00:00+00:00",
                "workers": [
                    {"name": "Queue Worker", "status": "healthy"},
                    {"name": "Token Monitor", "status": "inactive"}
                ]
            }]
        }""",
        )

    async def stub_connection_test(route: Route) -> None:
        connection_test_requested.set()
        assert route.request.post_data_json == {"integration": "plex"}
        await route.fulfill(
            status=200,
            content_type="application/json",
            body="""{
            "status": "healthy", "message": "Connection succeeded.",
            "checked_at": "2099-01-01T00:00:01+00:00"
        }""",
        )

    await page.route("**/api/health/recovery", stub_recovery)
    await page.route("**/api/health/recovery/test", stub_connection_test)
    await page.locator("#tab-diagnostics").click()
    await asyncio.wait_for(recovery_requested.wait(), timeout=5)
    check = page.locator("#recovery-checks-list .recovery-check").filter(has_text="Review configured integrations.")
    await check.wait_for(state="visible")
    assert "Telegram requires both a bot token and a chat ID." in await check.inner_text()
    await check.get_by_role("button", name="Open notification settings").wait_for(state="visible")
    await check.locator("details summary").click()
    assert "movie threshold: 90% (from runtime settings)" in await check.inner_text()
    workers = page.locator("#recovery-checks-list .recovery-worker-list")
    assert "Queue Worker" in await workers.inner_text()
    assert "Token Monitor" in await workers.inner_text()
    assert "Inactive" in await workers.inner_text()
    worker_check = page.locator('#recovery-checks-list .recovery-check[data-check-id="workers"]')
    await worker_check.get_by_role("button", name="View logs").wait_for(state="visible")

    await check.get_by_role("button", name="Test Plex").click()
    await asyncio.wait_for(connection_test_requested.wait(), timeout=5)
    result = check.locator(".recovery-test-result")
    await result.get_by_text("plex: Connection succeeded.").wait_for()
    assert await result.get_attribute("class") == "recovery-test-result recovery-test-healthy"
    assert recovery_request_count == 2

    await check.get_by_role("button", name="Open notification settings").click()
    await page.locator("#settings-panel-notifications").wait_for(state="visible")

    await page.set_viewport_size({"width": 390, "height": 844})
    footer = worker_check.locator(".recovery-check-footer")
    assert await footer.evaluate("element => element.scrollWidth <= element.clientWidth")


@pytest.mark.asyncio(loop_scope="session")
async def test_reconciliation_preview_confirmation_applies_preview_id(admin_dashboard_page: Page) -> None:
    """The browser confirms a preview summary and submits its preview ID for apply."""
    page = admin_dashboard_page
    preview_requested = asyncio.Event()
    apply_requested = asyncio.Event()
    apply_payload: dict = {}
    dialog_messages: list[str] = []

    async def stub_diff(route: Route) -> None:
        await route.fulfill(
            status=200,
            content_type="application/json",
            body="""{
            "diff": [{
                "id": "movie-123", "title": "Careful Match", "year": 2024, "type": "movie",
                "status": "trakt_only", "trakt_watched": true, "server_watched": false,
                "server": "plex", "action_recommended": "mark_watched_on_server"
            }]
        }""",
        )

    async def stub_preview(route: Route) -> None:
        preview_requested.set()
        assert route.request.post_data_json == {"direction": "all", "server": "plex"}
        await route.fulfill(
            status=200,
            content_type="application/json",
            body="""{
            "preview_id": "browser-preview-42", "total": 1,
            "actions": {"mark_server_watched": 1},
            "warnings": [{"title": "Careful Match"}], "items": []
        }""",
        )

    async def stub_apply(route: Route) -> None:
        apply_requested.set()
        apply_payload.update(route.request.post_data_json)
        await route.fulfill(
            status=200,
            content_type="application/json",
            body="""{
            "reconciled": 1, "failed": 0, "results": []
        }""",
        )

    async def accept_confirmation(dialog) -> None:
        dialog_messages.append(dialog.message)
        await dialog.accept()

    await page.route("**/api/sync/diff**", stub_diff)
    await page.route("**/api/sync/reconcile/preview", stub_preview)
    await page.route("**/api/sync/reconcile", stub_apply)
    page.on("dialog", accept_confirmation)

    await page.locator("#tab-trackers").click()
    await page.evaluate("openReconcileModal(true)")
    await page.locator("#reconcile-modal").wait_for(state="visible")
    await page.get_by_role("button", name="⚡ Reconcile All").click()
    await asyncio.wait_for(preview_requested.wait(), timeout=5)
    await asyncio.wait_for(apply_requested.wait(), timeout=5)

    assert len(dialog_messages) == 2
    assert "Careful Match" in dialog_messages[1]
    assert "title matching" in dialog_messages[1]
    assert apply_payload == {"preview_id": "browser-preview-42", "server": "plex"}
    await page.get_by_text("Reconciliation completed: 1 succeeded, 0 failed.").wait_for()


@pytest.mark.asyncio(loop_scope="session")
async def test_reconciliation_modal_server_to_server_preview_and_apply(admin_dashboard_page: Page) -> None:
    """Direct Server <-> Server reconciliation switches pairs, previews, and applies."""
    page = admin_dashboard_page
    preview_requested = asyncio.Event()
    apply_requested = asyncio.Event()
    diff_urls: list[str] = []
    preview_payload: dict = {}
    apply_payload: dict = {}

    async def stub_diff(route: Route) -> None:
        diff_urls.append(route.request.url)
        await route.fulfill(
            status=200,
            content_type="application/json",
            body="""{
            "diff": [{
                "id": "s2s:jellyfin:plex:movie:jellyfin:plex-10",
                "mode": "server_to_server",
                "server": "plex",
                "source_server": "jellyfin",
                "target_server": "plex",
                "origin_server": "jellyfin",
                "destination_server": "plex",
                "direction": "source_to_target",
                "title": "Dune: Part Two",
                "year": 2024,
                "type": "movie",
                "status": "source_only",
                "source_watched": true,
                "target_watched": false,
                "action_recommended": "mark_plex_watched",
                "matched_by": ["imdb", "tmdb"]
            }]
        }""",
        )

    async def stub_preview(route: Route) -> None:
        preview_requested.set()
        preview_payload.update(route.request.post_data_json)
        await route.fulfill(
            status=200,
            content_type="application/json",
            body="""{
            "preview_id": "s2s-preview-99",
            "mode": "server_to_server",
            "source_server": "jellyfin",
            "target_server": "plex",
            "total": 1,
            "actions": {"mark_plex_watched": 1},
            "warnings": [],
            "items": []
        }""",
        )

    async def stub_apply(route: Route) -> None:
        apply_requested.set()
        apply_payload.update(route.request.post_data_json)
        await route.fulfill(
            status=200,
            content_type="application/json",
            body="""{"reconciled": 1, "failed": 0, "results": []}""",
        )

    async def accept_confirmation(dialog) -> None:
        await dialog.accept()

    page_errors: list[str] = []
    page.on("pageerror", lambda exc: page_errors.append(str(exc)))
    await page.route("**/api/sync/diff**", stub_diff)
    await page.route("**/api/sync/reconcile/preview", stub_preview)
    await page.route("**/api/sync/reconcile", stub_apply)
    page.on("dialog", accept_confirmation)

    await page.locator("#tab-trackers").click()
    await page.evaluate("openReconcileModal(true)")
    await page.locator("#reconcile-modal").wait_for(state="visible")
    await page.locator("#recon-mode-btn-server").click()
    await page.locator("#recon-s2s-controls").wait_for(state="visible")
    await page.locator("#recon-swap-servers-btn").click()
    await page.get_by_text("Dune: Part Two (2024)").wait_for()
    await page.locator("#recon-s2s-controls").get_by_role("button", name="⚙️ Server Settings").click()
    await page.locator("#reconcile-settings-modal").wait_for(state="visible")
    await page.evaluate("closeReconcileSettingsModal()")
    await page.locator("#reconcile-settings-modal").wait_for(state="hidden")
    await page.get_by_role("button", name="⚡ Reconcile All").click()

    await asyncio.wait_for(preview_requested.wait(), timeout=5)
    await asyncio.wait_for(apply_requested.wait(), timeout=5)

    assert page_errors == []
    assert any("mode=server_to_server&source_server=plex&target_server=jellyfin" in u for u in diff_urls)
    assert any("mode=server_to_server&source_server=jellyfin&target_server=plex" in u for u in diff_urls)
    assert preview_payload == {
        "mode": "server_to_server",
        "source_server": "jellyfin",
        "target_server": "plex",
        "direction": "all",
    }
    assert apply_payload == {
        "preview_id": "s2s-preview-99",
        "mode": "server_to_server",
        "source_server": "jellyfin",
        "target_server": "plex",
        "direction": "all",
    }
    await page.get_by_text("Reconciliation completed: 1 succeeded, 0 failed.").wait_for()


@pytest.mark.asyncio(loop_scope="session")
async def test_cross_tracker_modal_shows_tmdb_match_and_source(admin_dashboard_page: Page) -> None:
    """Expose exact TMDb matching and the selected source of truth in the diff UI."""
    page = admin_dashboard_page
    diff = [
        {
            "id": "diff_rating_trakt_to_tmdb_movie_438631",
            "direction": "trakt_to_tmdb",
            "sync_type": "rating",
            "media_type": "movie",
            "title": "Dune",
            "year": 2021,
            "source_status": "9/10",
            "target_status": "7/10",
            "match_reason": "Matched by shared TMDb ID",
        }
    ]

    async def stub_api(route: Route) -> None:
        if "/api/cross-sync/status" in route.request.url:
            await route.fulfill(
                json={
                    "configured": True,
                    "tmdb_authenticated": True,
                    "trakt_authenticated": True,
                    "simkl_authenticated": False,
                }
            )
        elif "/api/cross-sync/diff" in route.request.url:
            await route.fulfill(json={"diff": diff})
        else:
            await route.continue_()

    await page.route("**/api/cross-sync/**", stub_api)
    await page.evaluate("openCrossSyncModal()")
    await page.locator("#cross-sync-modal").wait_for(state="visible")
    policy = page.locator("#cross-sync-conflict-policy")
    assert await policy.input_value() == "manual"
    assert await policy.locator("option").all_text_contents() == [
        "Manual selection",
        "Prefer Trakt",
        "Prefer Simkl",
        "Prefer TMDb",
        "Newest rating",
    ]
    await page.locator("button.cross-sync-tab").filter(has_text="TMDb ratings").click()
    row = page.locator("#cross-sync-tbody tr").filter(has_text="Dune")
    await row.wait_for(state="visible")
    assert "Matched by shared TMDb ID; Trakt is the source" in await row.inner_text()


@pytest.mark.asyncio(loop_scope="session")
async def test_queue_recovery_clears_filters_and_focuses_failed_row(dashboard_page: Page) -> None:
    """Queue recovery reveals a failure even when prior filters excluded it."""
    page = dashboard_page
    await page.wait_for_function("Array.isArray(allEvents) && allEvents.length > 0")
    await page.evaluate("""() => {
        const seed = allEvents[0];
        allEvents = [{
            ...seed, timestamp: '2099-01-01T00:00:00Z', title: 'Queue recovery failure',
            action: 'scrobble_stop', result_status: '500', type: 'movie', tracker_delivery: {trakt: 'failed'},
        }];
        renderRows(allEvents);
    }""")
    await page.locator(".activity-filter-chip[onclick*=\"setActivityFilter('status', 'success'\"]").click()
    await page.locator(".activity-filter-chip[onclick*=\"setActivityFilter('type', 'anime'\"]").click()
    await page.locator("#activity-search").fill("no match")
    user_values = await page.locator("#activity-user-filter option").evaluate_all(
        "options => options.map(option => option.value).filter(Boolean)"
    )
    assert user_values
    await page.locator("#activity-user-filter").select_option(user_values[0])
    await page.evaluate("openQueueRecovery()")
    assert (
        await page.locator(".activity-filter-chip[onclick*=\"setActivityFilter('status', 'failed'\"]").get_attribute(
            "aria-pressed"
        )
        == "true"
    )
    assert (
        await page.locator(".activity-filter-chip[onclick*=\"setActivityFilter('type', 'all'\"]").get_attribute(
            "aria-pressed"
        )
        == "true"
    )
    assert await page.locator("#activity-search").input_value() == ""
    assert await page.locator("#activity-user-filter").input_value() == ""
    assert await page.locator("#events-tbody .activity-row").filter(has_text="Queue recovery failure").count() == 1
    assert await page.evaluate("window.scrollY > 0")


@pytest.mark.asyncio(loop_scope="session")
async def test_dashboard_accessibility_scan_has_no_serious_violations(dashboard_page: Page) -> None:
    """Run axe-core against the rendered dashboard and reject serious WCAG issues."""
    axe_script = Path(__file__).resolve().parents[1] / "node_modules" / "axe-core" / "axe.min.js"
    assert axe_script.is_file(), "Install npm development dependencies before running browser tests"
    await dashboard_page.add_script_tag(path=str(axe_script))
    report = await dashboard_page.evaluate("""async () => {
        const result = await axe.run(document, {
            runOnly: {type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']}
        });
        return result.violations
            .filter(item => ['serious', 'critical'].includes(item.impact))
            .map(item => ({
                id: item.id, impact: item.impact, help: item.help,
                nodes: item.nodes.map(node => ({target: node.target, html: node.html}))
            }));
    }""")
    assert report == [], f"Serious accessibility violations: {report}"


@pytest.mark.asyncio(loop_scope="session")
async def test_watch_list_create_edit_and_import_flow(
    admin_dashboard_page: Page, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runtime
) -> None:
    """Create a list, add a title, rename it, and merge an imported list."""
    page = admin_dashboard_page
    accounts = DashboardAuthManager(tmp_path / "accounts.json")
    accounts.create_account("housemate", "a sufficiently long password", "member")
    monkeypatch.setattr(runtime, "dashboard_auth_mgr", accounts)
    await page.locator("#tab-watch-lists").click()
    await page.get_by_role("button", name="New list").click()
    dialog = page.locator("#watch-list-modal .watch-list-dialog-panel")
    await dialog.wait_for(state="visible")
    assert await dialog.get_attribute("role") == "dialog"
    assert await page.locator("#watch-list-modal").get_attribute("role") is None
    assert await dialog.get_attribute("aria-labelledby") == "watch-list-dialog-title"
    await page.locator("#watch-list-dialog-input").fill("Weekend queue")
    await page.locator("#watch-list-dialog-confirm").click()
    await page.locator("#watch-item-title").fill("Arrival")
    await page.get_by_role("button", name="Add item", exact=True).click()
    await page.get_by_text("Arrival", exact=True).wait_for()

    await page.get_by_role("button", name="Rename").click()
    await page.locator("#watch-list-dialog-input").fill("Favorites")
    await page.locator("#watch-list-dialog-confirm").click()
    await page.locator("#watch-list-select option").filter(has_text="Favorites").wait_for(state="attached")
    await page.get_by_role("button", name="Share").click()
    await page.locator("#watch-list-dialog-input").fill("housemate=viewer")
    async with page.expect_response(
        lambda response: response.request.method == "PUT" and response.url.endswith("/access")
    ) as saved:
        await page.locator("#watch-list-dialog-confirm").click()
    assert (await saved.value).ok
    shared_list_id = runtime.watch_list_mgr.get_all()["lists"][0]["id"]
    assert runtime.watch_list_mgr.access_role(shared_list_id, "housemate") == "viewer"

    await page.evaluate(
        "() => { importWatchListData({version:1,lists:[{name:'Imported picks',"
        "items:[{title:'Moon',media_type:'movie',year:2009}]}]}); }"
    )
    await page.locator("#watch-list-dialog-input").select_option("merge")
    await page.locator("#watch-list-dialog-confirm").click()
    await page.locator("#watch-list-select option").filter(has_text="Imported picks").wait_for(state="attached")


async def _read_watch_list_options(page: Page) -> list[tuple[str, str]]:
    pairs = await page.evaluate(
        "() => [...document.querySelectorAll('#watch-list-select option')].map(opt => [opt.textContent, opt.value])"
    )
    return [(str(label), str(value)) for label, value in pairs]


async def _reload_watch_lists_tab(page: Page) -> None:
    await page.reload(wait_until="domcontentloaded")
    await page.locator("#workspace-nav").wait_for(state="visible")
    await page.wait_for_function("document.documentElement.dataset.workspacesReady === 'true'")
    await page.locator("#tab-watch-lists").click()


def _is_watch_lists_get_response(response) -> bool:
    return response.request.method == "GET" and urlparse(response.url).path == "/api/watch-lists"


@pytest.mark.asyncio(loop_scope="session")
async def test_watch_list_selector_empty_and_single_list(admin_dashboard_page: Page, runtime) -> None:
    """Empty and single-list baselines render expected selector state and empty message."""
    page = admin_dashboard_page
    select = page.locator("#watch-list-select")
    options = page.locator("#watch-list-select option")

    await page.locator("#tab-watch-lists").click()
    await expect(options).to_have_count(0)
    await expect(page.locator("#watch-list-items")).to_contain_text("No watch lists yet")

    solo = runtime.watch_list_mgr.create_list("Solo")
    await _reload_watch_lists_tab(page)
    await expect(options).to_have_count(1)
    assert await _read_watch_list_options(page) == [("Solo", solo["id"])]
    await expect(select).to_have_value(solo["id"])


@pytest.mark.asyncio(loop_scope="session")
async def test_watch_list_selector_alphabetical_sorting(admin_dashboard_page: Page, runtime) -> None:
    """Sort list names A-Z case-insensitively with natural numbers, full names, and stable ties."""
    page = admin_dashboard_page
    options = page.locator("#watch-list-select option")

    zulu = runtime.watch_list_mgr.create_list("Zulu")
    alpha_lower = runtime.watch_list_mgr.create_list("alpha")
    archive = runtime.watch_list_mgr.create_list("The Archive")
    beta_first = runtime.watch_list_mgr.create_list("Beta")
    alpha_upper = runtime.watch_list_mgr.create_list("Alpha")
    list_10 = runtime.watch_list_mgr.create_list("List 10")
    list_2 = runtime.watch_list_mgr.create_list("List 2")
    beta_second = runtime.watch_list_mgr.create_list("Beta")

    await _reload_watch_lists_tab(page)
    await expect(options).to_have_count(8)
    assert await _read_watch_list_options(page) == [
        ("alpha", alpha_lower["id"]),
        ("Alpha", alpha_upper["id"]),
        ("Beta", beta_first["id"]),
        ("Beta", beta_second["id"]),
        ("List 2", list_2["id"]),
        ("List 10", list_10["id"]),
        ("The Archive", archive["id"]),
        ("Zulu", zulu["id"]),
    ]
    await expect(page.locator("#watch-list-select")).to_have_value(alpha_lower["id"])


@pytest.mark.asyncio(loop_scope="session")
async def test_watch_list_selector_loading_is_read_only(
    admin_dashboard_page: Page, runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sorting during load makes only GET /api/watch-lists and performs no persistence writes."""
    page = admin_dashboard_page
    options = page.locator("#watch-list-select option")
    message = page.locator("#watch-list-message")

    # Wait for the fixture's initial loadWatchLists() to settle before seeding or spying.
    await expect(message).not_to_have_text("")

    zulu = runtime.watch_list_mgr.create_list("Zulu")
    alpha = runtime.watch_list_mgr.create_list("alpha")
    beta = runtime.watch_list_mgr.create_list("Beta")

    raw_before = runtime.watch_list_mgr.file_path.read_bytes()
    stored_names_before = [entry["name"] for entry in runtime.watch_list_mgr.get_all()["lists"]]
    save_calls: list[str] = []

    def fail_on_save() -> None:
        save_calls.append("save")
        raise AssertionError("Unexpected persistence write during read-only watch-list load")

    def fail_on_atomic_write(*_args, **_kwargs) -> None:
        save_calls.append("atomic_write_json")
        raise AssertionError("Unexpected atomic_write_json call during read-only watch-list load")

    monkeypatch.setattr(runtime.watch_list_mgr, "_save", fail_on_save)
    monkeypatch.setattr("app.services.watch_list_manager.atomic_write_json", fail_on_atomic_write)
    watch_list_requests: list[tuple[str, str]] = []

    def record_request(req) -> None:
        parsed = urlparse(req.url)
        if parsed.path.startswith("/api/watch-lists"):
            watch_list_requests.append((req.method, parsed.path))

    page.on("request", record_request)
    try:
        await _reload_watch_lists_tab(page)
        await expect(options).to_have_count(3)
        await expect(message).to_contain_text("3 shared or personal lists available.")
        await page.wait_for_load_state("networkidle")
    finally:
        page.remove_listener("request", record_request)

    assert await _read_watch_list_options(page) == [
        ("alpha", alpha["id"]),
        ("Beta", beta["id"]),
        ("Zulu", zulu["id"]),
    ]
    assert save_calls == []
    assert runtime.watch_list_mgr.file_path.read_bytes() == raw_before
    assert [entry["name"] for entry in runtime.watch_list_mgr.get_all()["lists"]] == stored_names_before
    assert watch_list_requests == [("GET", "/api/watch-lists")]


@pytest.mark.asyncio(loop_scope="session")
async def test_watch_list_selector_preserves_selection_on_refresh(admin_dashboard_page: Page, runtime) -> None:
    """In-page refresh preserves selected list ID and content even when its option index shifts."""
    page = admin_dashboard_page
    select = page.locator("#watch-list-select")
    options = page.locator("#watch-list-select option")
    item_titles = page.locator("#watch-list-items strong")

    runtime.watch_list_mgr.create_list("Zulu")
    beta = runtime.watch_list_mgr.create_list("Beta")
    runtime.watch_list_mgr.add_item(beta["id"], {"title": "Beta Refresh Movie", "media_type": "movie"})
    runtime.watch_list_mgr.create_list("alpha")

    await _reload_watch_lists_tab(page)
    await expect(options).to_have_count(3)
    await select.select_option(value=beta["id"])
    await expect(select).to_have_value(beta["id"])
    await expect(item_titles).to_have_text(["Beta Refresh Movie"])
    options_before = await _read_watch_list_options(page)
    assert options_before[1] == ("Beta", beta["id"])

    abacus = runtime.watch_list_mgr.create_list("Abacus")
    async with page.expect_response(_is_watch_lists_get_response) as refreshed:
        await page.locator("#watch-list-refresh-availability").click()
    assert (await refreshed.value).ok
    await expect(options).to_have_count(4)
    options_after = await _read_watch_list_options(page)
    assert options_after[0] == ("Abacus", abacus["id"])
    assert options_after[2] == ("Beta", beta["id"])
    await expect(select).to_have_value(beta["id"])
    await expect(item_titles).to_have_text(["Beta Refresh Movie"])


@pytest.mark.asyncio(loop_scope="session")
async def test_watch_list_selector_preserves_second_duplicate_selection_on_refresh(
    admin_dashboard_page: Page, runtime
) -> None:
    """In-page refresh preserves the second identically named list by exact ID and content."""
    page = admin_dashboard_page
    select = page.locator("#watch-list-select")
    options = page.locator("#watch-list-select option")
    item_titles = page.locator("#watch-list-items strong")

    zulu = runtime.watch_list_mgr.create_list("Zulu")
    runtime.watch_list_mgr.add_item(zulu["id"], {"title": "Zulu Movie", "media_type": "movie"})
    first_beta = runtime.watch_list_mgr.create_list("Beta")
    runtime.watch_list_mgr.add_item(first_beta["id"], {"title": "First Duplicate Movie", "media_type": "movie"})
    second_beta = runtime.watch_list_mgr.create_list("Beta")
    runtime.watch_list_mgr.add_item(second_beta["id"], {"title": "Second Duplicate Movie", "media_type": "movie"})

    await _reload_watch_lists_tab(page)
    await expect(options).to_have_count(3)
    options_before = await _read_watch_list_options(page)
    assert options_before == [
        ("Beta", first_beta["id"]),
        ("Beta", second_beta["id"]),
        ("Zulu", zulu["id"]),
    ]

    await select.select_option(value=second_beta["id"])
    await expect(select).to_have_value(second_beta["id"])
    await expect(item_titles).to_have_text(["Second Duplicate Movie"])
    index_before = [value for _, value in options_before].index(second_beta["id"])
    assert index_before == 1

    abacus = runtime.watch_list_mgr.create_list("Abacus")
    availability_posts: list[str] = []

    def record_post(req) -> None:
        parsed = urlparse(req.url)
        if req.method == "POST" and parsed.path.startswith("/api/watch-lists/"):
            availability_posts.append(parsed.path)

    page.on("request", record_post)
    try:
        async with page.expect_response(_is_watch_lists_get_response) as refreshed:
            await page.locator("#watch-list-refresh-availability").click()
        assert (await refreshed.value).ok
        await expect(options).to_have_count(4)
    finally:
        page.remove_listener("request", record_post)

    assert availability_posts == [f"/api/watch-lists/{second_beta['id']}/availability"]
    options_after = await _read_watch_list_options(page)
    assert options_after == [
        ("Abacus", abacus["id"]),
        ("Beta", first_beta["id"]),
        ("Beta", second_beta["id"]),
        ("Zulu", zulu["id"]),
    ]
    index_after = [value for _, value in options_after].index(second_beta["id"])
    assert index_after == 2
    assert index_after != index_before
    await expect(select).to_have_value(second_beta["id"])
    assert await select.input_value() != first_beta["id"]
    await expect(item_titles).to_have_text(["Second Duplicate Movie"])


@pytest.mark.asyncio(loop_scope="session")
async def test_watch_list_selector_rename_preserves_item_preferences(admin_dashboard_page: Page, runtime) -> None:
    """Renaming a list repositions it to a non-zero A-Z index while preserving ID and item sort preference."""
    page = admin_dashboard_page
    select = page.locator("#watch-list-select")
    options = page.locator("#watch-list-select option")
    item_titles = page.locator("#watch-list-items strong")
    sort_select = page.locator("#wl-sort-select")

    anchor = runtime.watch_list_mgr.create_list("00 Anchor")
    beta = runtime.watch_list_mgr.create_list("Beta")
    zulu = runtime.watch_list_mgr.create_list("Zulu")
    runtime.watch_list_mgr.add_item(zulu["id"], {"title": "Zebra Movie", "media_type": "movie"})
    runtime.watch_list_mgr.add_item(zulu["id"], {"title": "Alpha Movie", "media_type": "movie"})

    await _reload_watch_lists_tab(page)
    await expect(options).to_have_count(3)
    await select.select_option(value=zulu["id"])
    await expect(item_titles).to_have_text(["Zebra Movie", "Alpha Movie"])
    await sort_select.select_option("alpha_asc")
    await expect(item_titles).to_have_text(["Alpha Movie", "Zebra Movie"])

    await page.get_by_role("button", name="Rename").click()
    await page.locator("#watch-list-dialog-input").fill("Alpha")
    async with page.expect_response(_is_watch_lists_get_response) as renamed:
        await page.locator("#watch-list-dialog-confirm").click()
    assert (await renamed.value).ok
    await expect(options.nth(1)).to_have_text("Alpha")
    assert await _read_watch_list_options(page) == [
        ("00 Anchor", anchor["id"]),
        ("Alpha", zulu["id"]),
        ("Beta", beta["id"]),
    ]
    await expect(select).to_have_value(zulu["id"])
    await expect(sort_select).to_have_value("alpha_asc")
    await expect(item_titles).to_have_text(["Alpha Movie", "Zebra Movie"])

    await sort_select.select_option("custom")
    await expect(item_titles).to_have_text(["Zebra Movie", "Alpha Movie"])


@pytest.mark.asyncio(loop_scope="session")
async def test_watch_list_selector_create_and_import_are_sorted(admin_dashboard_page: Page, runtime) -> None:
    """Created and merge-imported lists appear in A-Z order while keeping a non-zero selected ID."""
    page = admin_dashboard_page
    select = page.locator("#watch-list-select")
    options = page.locator("#watch-list-select option")

    archive = runtime.watch_list_mgr.create_list("The Archive")
    runtime.watch_list_mgr.create_list("List 10")
    runtime.watch_list_mgr.create_list("Beta")
    runtime.watch_list_mgr.create_list("00 First")
    runtime.watch_list_mgr.create_list("List 2")

    await _reload_watch_lists_tab(page)
    await expect(options).to_have_count(5)
    await select.select_option(value=archive["id"])
    await expect(select).to_have_value(archive["id"])

    await page.get_by_role("button", name="New list").click()
    await page.locator("#watch-list-dialog-input").fill("Middle List")
    async with page.expect_response(_is_watch_lists_get_response) as created:
        await page.locator("#watch-list-dialog-confirm").click()
    assert (await created.value).ok
    await expect(options).to_have_count(6)
    options_after_create = await _read_watch_list_options(page)
    assert [label for label, _ in options_after_create] == [
        "00 First",
        "Beta",
        "List 2",
        "List 10",
        "Middle List",
        "The Archive",
    ]
    assert options_after_create[5] == ("The Archive", archive["id"])
    await expect(select).to_have_value(archive["id"])

    await page.evaluate(
        "() => { importWatchListData({version:1,lists:[{name:'Charlie Import',"
        "items:[{title:'Moon',media_type:'movie',year:2009}]}]}); }"
    )
    await page.locator("select#watch-list-dialog-input").select_option("merge")
    async with page.expect_response(_is_watch_lists_get_response) as imported:
        await page.locator("#watch-list-dialog-confirm").click()
    assert (await imported.value).ok
    await expect(options).to_have_count(7)
    options_after_import = await _read_watch_list_options(page)
    assert [label for label, _ in options_after_import] == [
        "00 First",
        "Beta",
        "Charlie Import",
        "List 2",
        "List 10",
        "Middle List",
        "The Archive",
    ]
    assert options_after_import[6] == ("The Archive", archive["id"])
    await expect(select).to_have_value(archive["id"])


@pytest.mark.asyncio(loop_scope="session")
async def test_watch_list_selector_delete_falls_back_to_first_sorted_list(admin_dashboard_page: Page, runtime) -> None:
    """Deleting the selected list removes it and falls back to the first sorted list and its items."""
    page = admin_dashboard_page
    select = page.locator("#watch-list-select")
    options = page.locator("#watch-list-select option")
    item_titles = page.locator("#watch-list-items strong")

    zulu = runtime.watch_list_mgr.create_list("Zulu")
    abacus = runtime.watch_list_mgr.create_list("Abacus")
    runtime.watch_list_mgr.add_item(abacus["id"], {"title": "Abacus Fallback Movie", "media_type": "movie"})
    first_list = runtime.watch_list_mgr.create_list("00 First")
    runtime.watch_list_mgr.add_item(first_list["id"], {"title": "Deleted List Movie", "media_type": "movie"})

    await _reload_watch_lists_tab(page)
    await expect(options).to_have_count(3)
    assert [label for label, _ in await _read_watch_list_options(page)] == ["00 First", "Abacus", "Zulu"]
    await expect(select).to_have_value(first_list["id"])
    await expect(item_titles).to_have_text(["Deleted List Movie"])

    await page.get_by_role("button", name="Delete list").click()
    async with page.expect_response(_is_watch_lists_get_response) as deleted:
        await page.locator("#watch-list-dialog-confirm").click()
    assert (await deleted.value).ok
    await expect(options).to_have_count(2)
    remaining_options = await _read_watch_list_options(page)
    assert remaining_options == [("Abacus", abacus["id"]), ("Zulu", zulu["id"])]
    assert first_list["id"] not in [value for _, value in remaining_options]
    await expect(select).to_have_value(abacus["id"])
    await expect(item_titles).to_have_text(["Abacus Fallback Movie"])


@pytest.mark.asyncio(loop_scope="session")
async def test_watch_list_selector_member_visibility_alphabetized(
    browser: Browser, runtime, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Member watch-list dropdown shows only authorized lists in A-Z order."""
    from unittest.mock import AsyncMock

    import httpx

    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "pw-wl-sort-secret")
    monkeypatch.setattr(runtime.Config, "ALLOW_OPEN_ADMIN", False)
    manager = WatchListManager(tmp_path / "member-watch-lists.json")
    monkeypatch.setattr(runtime, "watch_list_mgr", manager)
    auth = DashboardAuthManager(tmp_path / "member-accounts.json")
    auth.create_account("alice", "synthetic-password", role="member")
    auth.create_account("bob", "synthetic-password", role="member")
    monkeypatch.setattr(runtime, "dashboard_auth_mgr", auth)
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: False)
    monkeypatch.setattr(runtime.reverse_sync_mgr, "get_status", AsyncMock(return_value={}))
    monkeypatch.setattr(runtime.cloud_sync_mgr, "get_status", lambda: {})
    monkeypatch.setattr(runtime.arr_bridge, "get_ecosystem_status", AsyncMock(return_value={}))
    monkeypatch.setattr(runtime.arr_bridge, "get_status", AsyncMock(return_value={}))
    monkeypatch.setattr(runtime.multi_tracker, "get_status", AsyncMock(return_value={"trackers": {}}))
    runtime._failed_unlock_attempts.clear()

    zulu_shared = manager.create_list("Zulu Shared", owner="admin")
    manager.set_members(zulu_shared["id"], {"alice": "viewer"})
    manager.create_list("Alpha Private", owner="bob")
    delta_personal = manager.create_list("delta personal", owner="alice")
    beta_shared = manager.create_list("Beta Shared", owner="admin")
    manager.set_members(beta_shared["id"], {"alice": "editor"})
    manager.create_list("Secret Admin", owner="admin")

    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=runtime.app), base_url="http://dashboard.test")
    context = None
    page = None
    closed = False
    try:
        context = await browser.new_context(viewport={"width": 1280, "height": 900})
        page = await context.new_page()

        async def serve_session(route: Route) -> None:
            if closed:
                return
            parsed = urlparse(route.request.url)
            if parsed.hostname != "dashboard.test":
                await route.abort()
                return
            path_with_query = parsed.path + (f"?{parsed.query}" if parsed.query else "")
            headers = {"content-type": route.request.headers.get("content-type", "application/json")}
            if "x-csrf-token" in route.request.headers:
                headers["x-csrf-token"] = route.request.headers["x-csrf-token"]
            response = await client.request(
                route.request.method,
                path_with_query,
                content=route.request.post_data,
                headers=headers,
            )
            if closed:
                return
            await route.fulfill(
                status=response.status_code,
                content_type=response.headers.get("content-type", "text/plain"),
                body=response.content,
            )

        await page.route("**/*", serve_session)
        await page.goto("http://dashboard.test/", wait_until="networkidle")

        login_status = await page.evaluate(
            """async () => {
                const res = await fetch('/api/account/login', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({username: 'alice', password: 'synthetic-password'}),
                });
                return res.status;
            }"""
        )
        assert login_status == 200

        await page.reload(wait_until="networkidle")
        await page.locator("#workspace-nav").wait_for(state="visible")
        await page.wait_for_function("document.documentElement.dataset.workspacesReady === 'true'")
        await page.locator("#tab-watch-lists").click()
        await expect(page.locator("#watch-list-select option")).to_have_count(3)
        member_options = await _read_watch_list_options(page)
        assert member_options == [
            ("Beta Shared", beta_shared["id"]),
            ("delta personal", delta_personal["id"]),
            ("Zulu Shared", zulu_shared["id"]),
        ]
        labels = [label for label, _ in member_options]
        assert "Alpha Private" not in labels
        assert "Secret Admin" not in labels
        await expect(page.locator("#watch-list-select")).to_have_value(beta_shared["id"])
    finally:
        closed = True
        if page is not None:
            await page.unroute_all(behavior="ignoreErrors")
        if context is not None:
            await context.close()
        await client.aclose()


@pytest.mark.asyncio(loop_scope="session")
async def test_watch_list_selector_demo_mode_unchanged(dashboard_page: Page) -> None:
    """Demo watch-list dropdown stays read-only with its single fixture list."""
    page = dashboard_page
    await page.locator("#tab-watch-lists").click()
    options = page.locator("#watch-list-select option")
    await expect(options).to_have_count(1)
    assert await _read_watch_list_options(page) == [("Weekend picks", "demo-watch-list")]
    await expect(page.locator("#watch-list-select")).to_be_disabled()
    await expect(page.locator("#wl-sort-select")).to_be_enabled()


@pytest.mark.asyncio(loop_scope="session")
async def test_explicit_api_helper_csrf_errors_loading_and_cancellation_without_fetch_patch(
    admin_dashboard_page: Page,
) -> None:
    """CQ-030: Verify native window.fetch is untouched and OmniscrobbleApi handles CSRF, errors, loading, and aborts."""
    page = admin_dashboard_page
    await page.context.add_cookies(
        [{"name": "csrf_token", "value": "cq030-csrf-fixture", "url": "http://dashboard.test"}]
    )
    seen_headers: list[tuple[str, str | None]] = []

    async def handle_api_probe(route: Route) -> None:
        method = route.request.method
        seen_headers.append((method, route.request.headers.get("x-csrf-token")))
        url = route.request.url
        if "mode=auth-fail" in url:
            await route.fulfill(status=401, json={"detail": "Session expired"})
            return
        if "mode=bad-gateway" in url:
            await route.fulfill(status=502, content_type="text/html", body="<html>Bad Gateway</html>")
            return
        if "mode=bad-json" in url:
            await route.fulfill(status=200, content_type="application/json", body="not-json")
            return
        if "mode=slow" in url:
            await asyncio.sleep(0.5)
            await route.fulfill(status=200, json={"slow": True})
            return
        await route.fulfill(status=200, json={"ok": True, "method": method})

    await page.route("**/api/cq030-probe*", handle_api_probe)

    result = await page.evaluate("""async () => {
        const api = window.OmniscrobbleApi;
        const nativeFetchUntouched = String(window.fetch).includes('[native code]');

        // 1. GET omits CSRF; POST attaches CSRF and serializes json.
        const getData = await api.apiGet('/api/cq030-probe?mode=ok');
        const postData = await api.apiPost('/api/cq030-probe?mode=ok', { ping: 1 });

        // 2. Auth failure populates ApiError.isAuthError and calls onAuthError.
        let authHookStatus = null;
        let authErrorSummary = null;
        try {
            await api.apiGet('/api/cq030-probe?mode=auth-fail', {
                onAuthError: (err) => { authHookStatus = err.status; },
            });
        } catch (err) {
            authErrorSummary = {
                name: err.name,
                status: err.status,
                isAuthError: err.isAuthError,
                message: err.message,
            };
        }

        // 3. Non-JSON 502 error falls back cleanly without SyntaxError.
        let gatewaySummary = null;
        try {
            await api.apiPost('/api/cq030-probe?mode=bad-gateway', {}, { errorMessage: 'Upstream unavailable.' });
        } catch (err) {
            gatewaySummary = { name: err.name, status: err.status, message: err.message };
        }

        // 4. Unreadable 200 JSON throws ApiError.
        let badJsonSummary = null;
        try {
            await api.apiGet('/api/cq030-probe?mode=bad-json');
        } catch (err) {
            badJsonSummary = { name: err.name, status: err.status, message: err.message };
        }

        // 5. Loading hook toggles element disabled/aria-busy/text and restores on error.
        const btn = document.createElement('button');
        btn.textContent = 'Save';
        const loadingStates = [];
        let busyWhileInFlight = false;
        try {
            await api.apiGet('/api/cq030-probe?mode=auth-fail', {
                loading: (busy) => {
                    loadingStates.push(busy);
                },
            });
        } catch (_) {}
        try {
            const p = api.apiGet('/api/cq030-probe?mode=slow', {
                cancelKey: 'cq030-loading-probe',
                loading: { element: btn, busyText: 'Saving…', idleText: 'Save' },
            });
            busyWhileInFlight = (
                btn.disabled
                && btn.getAttribute('aria-busy') === 'true'
                && btn.textContent === 'Saving…'
            );
            api.cancelRequest('cq030-loading-probe');
            await p;
        } catch (err) {
            if (!api.isAbortError(err)) throw err;
        }
        const restoredAfterCancel = (
            !btn.disabled
            && btn.getAttribute('aria-busy') === null
            && btn.textContent === 'Save'
        );

        // 6. Superseded cancelKey aborts earlier request while later request resolves.
        const first = api.apiGet('/api/cq030-probe?mode=slow', { cancelKey: 'cq030-supersede' })
            .then(() => 'resolved')
            .catch((err) => (api.isAbortError(err) ? 'aborted' : 'other-error'));
        const second = await api.apiGet('/api/cq030-probe?mode=ok', { cancelKey: 'cq030-supersede' });
        const firstOutcome = await first;

        return {
            nativeFetchUntouched,
            getData,
            postData,
            authHookStatus,
            authErrorSummary,
            gatewaySummary,
            badJsonSummary,
            loadingStates,
            busyWhileInFlight,
            restoredAfterCancel,
            firstOutcome,
            secondOk: second.ok,
        };
    }""")

    assert result["nativeFetchUntouched"] is True
    assert result["getData"] == {"ok": True, "method": "GET"}
    assert result["postData"] == {"ok": True, "method": "POST"}
    assert result["authHookStatus"] == 401
    assert result["authErrorSummary"] == {
        "name": "ApiError",
        "status": 401,
        "isAuthError": True,
        "message": "Session expired",
    }
    assert result["gatewaySummary"] == {
        "name": "ApiError",
        "status": 502,
        "message": "Upstream unavailable.",
    }
    assert result["badJsonSummary"]["name"] == "ApiError"
    assert result["badJsonSummary"]["status"] == 200
    assert result["loadingStates"] == [True, False]
    assert result["busyWhileInFlight"] is True
    assert result["restoredAfterCancel"] is True
    assert result["firstOutcome"] == "aborted"
    assert result["secondOk"] is True

    get_csrf = [token for method, token in seen_headers if method == "GET"]
    post_csrf = [token for method, token in seen_headers if method == "POST"]
    assert get_csrf and all(token is None for token in get_csrf)
    assert post_csrf == ["cq030-csrf-fixture", "cq030-csrf-fixture"]


@pytest.mark.asyncio(loop_scope="session")
async def test_es_module_bundle_registers_explicit_exports_and_encapsulates_private_state(
    admin_dashboard_page: Page,
) -> None:
    """CQ-031: Verify all 19 ES modules register exports while keeping module-private state off window."""
    result = await admin_dashboard_page.evaluate("""() => {
        const registry = window.OmniscrobbleModules || {};
        const moduleNames = Object.keys(registry).sort();
        const privateSymbols = [
            'activeApiControllers',
            'incognitoPauseState',
            'incognitoSubmitting',
            'simklPollInterval',
            'arrAddCandidate',
            'activeReconSettingsTab',
            'buildApiHeaders',
            'canListIncognitoSessions',
            'accountRequest',
            'watchListRequest',
        ];
        const leakedPrivate = privateSymbols.filter((name) => name in window);
        return {
            moduleCount: moduleNames.length,
            hasPriorityModules: [
                './api.js',
                './incognito.js',
                './core.js',
                './settings.js',
                './webhook_tests.js',
                './tracker_auth.js',
                './command_palette.js',
            ].every((name) => name in registry),
            apiExportsValid: typeof registry['./api.js']?.apiFetch === 'function'
                && typeof registry['./api.js']?.escapeHtml === 'function',
            incognitoExportsValid: typeof registry['./incognito.js']?.openIncognitoControls === 'function',
            settingsExportsValid: typeof registry['./settings.js']?.openSettingsModal === 'function',
            commandPaletteExportsValid: typeof registry['./command_palette.js']?.toggleCommandPalette === 'function',
            leakedPrivate,
        };
    }""")

    assert result["moduleCount"] == 25
    assert result["hasPriorityModules"] is True
    assert result["apiExportsValid"] is True
    assert result["incognitoExportsValid"] is True
    assert result["settingsExportsValid"] is True
    assert result["commandPaletteExportsValid"] is True
    assert result["leakedPrivate"] == []


@pytest.mark.asyncio(loop_scope="session")
async def test_shared_ui_primitives_manage_modals_banners_selection_search_and_pagination(
    admin_dashboard_page: Page,
) -> None:
    """CQ-032: Verify unified ui.js modal registry (incl. Incognito), banners, selection, search, and pagination."""
    page = admin_dashboard_page
    result = await page.evaluate("""() => {
        const ui = window.OmniscrobbleUi;

        // 1. Unified modal registry open/close + onClose hook.
        const testOverlay = document.createElement('div');
        testOverlay.id = 'cq032-probe-modal';
        testOverlay.className = 'modal';
        testOverlay.style.display = 'none';
        document.body.appendChild(testOverlay);
        let closeHookCount = 0;
        ui.registerModal('cq032-probe-modal', { onClose: () => { closeHookCount += 1; } });
        ui.openModal('cq032-probe-modal');
        const opened = ui.isModalOpen('cq032-probe-modal');
        ui.closeAllModals();
        const closed = !ui.isModalOpen('cq032-probe-modal');
        testOverlay.remove();

        // 2. Status banner helper toggles tones and hides cleanly.
        const banner = document.createElement('div');
        ui.setStatusBanner(banner, 'Saved cleanly', { tone: 'success' });
        const bannerVisible = banner.style.display === 'block' && banner.textContent === 'Saved cleanly';
        ui.hideStatusBanner(banner);
        const bannerHidden = banner.style.display === 'none';

        // 3. Selection state sync updates count, button, and master indeterminate state.
        const countEl = document.createElement('span');
        countEl.id = 'cq032-sel-count';
        const btnEl = document.createElement('button');
        btnEl.id = 'cq032-sel-btn';
        const masterEl = document.createElement('input');
        masterEl.type = 'checkbox';
        masterEl.id = 'cq032-sel-master';
        document.body.append(countEl, btnEl, masterEl);
        const selected = new Set(['a']);
        ui.syncSelectionState({
            totalCount: 2,
            selectedIds: selected,
            masterCheckboxId: 'cq032-sel-master',
            countElementId: 'cq032-sel-count',
            actionButtonId: 'cq032-sel-btn',
            actionButtonLabel: (n) => `Sync (${n})`,
        });
        const selSummary = {
            countText: countEl.textContent,
            btnText: btnEl.textContent,
            btnDisabled: btnEl.disabled,
            masterIndeterminate: masterEl.indeterminate,
        };
        countEl.remove();
        btnEl.remove();
        masterEl.remove();

        // 4. DOM search filter and pagination helpers.
        const wrap = document.createElement('div');
        wrap.innerHTML = '<span class="cq032-chip" data-title="severance">Severance</span>'
            + '<span class="cq032-chip" data-title="fallout">Fallout</span>';
        document.body.appendChild(wrap);
        const matchedCount = ui.filterElementsByQuery('.cq032-chip', 'sev');
        wrap.remove();

        const page2 = ui.paginateList([1, 2, 3, 4, 5], 2, 2);
        const clamped = ui.paginateList([1, 2, 3], 99, 2);
        const allMode = ui.paginateList([1, 2, 3], 1, 'all');

        return {
            opened,
            closed,
            closeHookCount,
            bannerVisible,
            bannerHidden,
            selSummary,
            matchedCount,
            page2,
            clampedPage: clamped.page,
            allCount: allMode.items.length,
        };
    }""")

    assert result["opened"] is True
    assert result["closed"] is True
    assert result["closeHookCount"] == 1
    assert result["bannerVisible"] is True
    assert result["bannerHidden"] is True
    assert result["selSummary"] == {
        "countText": "1",
        "btnText": "Sync (1)",
        "btnDisabled": False,
        "masterIndeterminate": True,
    }
    assert result["matchedCount"] == 1
    assert result["page2"]["items"] == [3, 4]
    assert result["page2"]["totalPages"] == 3
    assert result["clampedPage"] == 2
    assert result["allCount"] == 3

    # Verify Escape closes the Incognito modal through the unified modal registry.
    await page.locator("#incognito-status-button").click()
    dialog = page.get_by_role("dialog", name="Incognito", exact=True)
    await dialog.wait_for(state="visible")
    await page.keyboard.press("Escape")
    await dialog.wait_for(state="hidden")


@pytest.mark.asyncio(loop_scope="session")
async def test_diagnostics_bundle_download_and_decision_trace_ui(admin_dashboard_page: Page, runtime) -> None:
    """Admin can download the redacted support bundle and inspect pipeline traces in Activity and Webhook Inspector."""
    page = admin_dashboard_page

    # Seed one below-threshold stop event + matching webhook capture with a structured decision trace
    trace = [
        {"gate": "auth", "status": "pass"},
        {"gate": "server_enabled", "status": "pass", "detail": "plex"},
        {"gate": "user_allowed", "status": "pass"},
        {"gate": "media_filter", "status": "pass"},
        {"gate": "incognito", "status": "pass"},
        {"gate": "automation_rule", "status": "pass"},
        {"gate": "threshold", "status": "skip", "detail": "64.2% < 90.0% movie threshold"},
        {"gate": "delivery", "status": "pass", "detail": "trakt: ok"},
    ]
    media = ParsedMedia(
        event="media.stop",
        media_type="movie",
        title="Dune: Part Two",
        year=2024,
        progress=64.2,
        username="alice",
        server_type="plex",
        ids={"imdb": "tt15239678"},
    )
    event_id = runtime.log_event(media, "playback_stopped", {"status": "ok"}, decision_trace=trace)
    runtime.webhook_debugger.record(
        source="plex",
        endpoint="/webhook",
        payload={"event": "media.stop", "Metadata": {"title": "Dune: Part Two"}},
        status="processed",
        reason="Stopped below threshold",
        media_title="Dune: Part Two",
        decision_trace=trace,
    )

    # 1. Refresh activity feed and expand Details to verify the decision trace pill strip
    await page.evaluate("window.fetchEvents()")
    detail_btn = page.locator(f'[data-event-detail-toggle="{event_id}"]')
    await detail_btn.wait_for(state="visible")
    await detail_btn.click()

    details_row = page.locator(f"#event-details-{event_id}")
    await details_row.wait_for(state="visible")
    trace_strip = details_row.locator(".decision-trace-strip")
    await trace_strip.wait_for(state="visible")
    skip_pill = trace_strip.locator(".decision-gate-skip")
    assert "64.2% < 90.0% movie threshold" in (await skip_pill.inner_text())

    # 2. Open Webhook Inspector and verify the trace auto-expands for the skipped threshold gate
    await page.evaluate("window.openWebhookDebuggerModal()")
    inspector_trace = page.locator("#webhook-debugger-list .webhook-trace-details[open]")
    await inspector_trace.first.wait_for(state="visible")
    assert "64.2% < 90.0% movie threshold" in (await inspector_trace.first.inner_text())
    await page.keyboard.press("Escape")
    await page.locator("#diagnostics-modal").wait_for(state="hidden")

    # 3. Switch to System workspace and trigger 1-click Download Diagnostic Bundle
    await page.locator("#tab-diagnostics").click()
    bundle_btn = page.locator("#download-diagnostics-bundle-btn")
    await bundle_btn.wait_for(state="visible")
    assert await bundle_btn.get_attribute("aria-describedby") == "diagnostics-bundle-notice"
    assert "excluding tokens" in (await page.locator("#diagnostics-bundle-notice").inner_text()).lower()

    async with page.expect_download() as download_info:
        await bundle_btn.click()
    download = await download_info.value
    assert download.suggested_filename.startswith("omniscrobble-diagnostics-")
    assert download.suggested_filename.endswith(".json")
    downloaded_path = await download.path()
    assert downloaded_path is not None
    bundle_payload = json.loads(Path(downloaded_path).read_text(encoding="utf-8"))
    assert bundle_payload["bundle_version"] == 1
    assert "redaction_notice" in bundle_payload
    await page.wait_for_function(
        "() => (document.getElementById('diagnostics-bundle-status')?.textContent || '')"
        ".includes('Downloaded omniscrobble-diagnostics-')"
    )

    # 4. Verify mobile (390px) Activity card does not crush decision trace pills or overflow
    await page.set_viewport_size({"width": 390, "height": 844})
    await page.locator("#tab-operations").click()
    await details_row.wait_for(state="visible")
    trace_box = await trace_strip.bounding_box()
    assert trace_box is not None and trace_box["width"] > 200
    assert await page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")


@pytest.mark.asyncio(loop_scope="session")
async def test_ops_queue_inspector_retry_and_discard(admin_dashboard_page: Page, runtime) -> None:
    page = admin_dashboard_page
    item_id = runtime.queue_mgr.enqueue("sync_ratings", {}, error="network timeout", status="failed")
    await page.get_by_text("Queue Inspector", exact=True).click()
    await expect(page.get_by_role("table", name="Offline queue items")).to_contain_text("Sync ratings")
    await page.get_by_role("button", name=f"Retry queue item {item_id}").click()
    await expect(page.get_by_role("table", name="Offline queue items")).to_contain_text("pending")
    page.once("dialog", lambda dialog: dialog.accept())
    await page.get_by_role("button", name=f"Discard queue item {item_id}").click()
    await expect(page.locator("#queue-inspector-status")).to_have_text("No matching queue items.")


@pytest.mark.asyncio(loop_scope="session")
async def test_ops_webhook_listen_mode_shows_disabled_listener(admin_dashboard_page: Page, runtime) -> None:
    page = admin_dashboard_page
    await page.evaluate("openSettingsModal('servers')")
    listener = page.get_by_role("button", name="Test Incoming Webhook (Listen Mode)")
    async with page.expect_response(lambda response: response.url.endswith("/api/debug/listen-status")):
        await listener.click()
    runtime.settings_mgr.set_server_enabled("jellyfin", False)
    async with make_async_test_client(runtime.app) as client:
        response = await client.post(
            "/webhook/jellyfin", headers={"x-webhook-secret": runtime.Config.WEBHOOK_SECRET}, json={}
        )
        assert response.status_code == 200
    await expect(page.locator("#webhook-listen-result")).to_contain_text("The listener is disabled.")
    await expect(listener).to_be_enabled()


@pytest.mark.asyncio(loop_scope="session")
async def test_member_login_clears_prior_admin_unlock_in_browser(
    browser: Browser, runtime, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import AsyncMock

    import httpx

    monkeypatch.setattr(runtime.Config, "WEBHOOK_SECRET", "pw-phase1a-secret")
    monkeypatch.setattr(runtime.Config, "ALLOW_OPEN_ADMIN", False)
    auth = DashboardAuthManager(tmp_path / "pw-accounts.json")
    auth.create_account("pw-member", "synthetic-password", role="member")
    monkeypatch.setattr(runtime, "dashboard_auth_mgr", auth)
    monkeypatch.setattr(runtime.trakt, "is_authenticated", lambda: False)
    monkeypatch.setattr(runtime.reverse_sync_mgr, "get_status", AsyncMock(return_value={}))
    monkeypatch.setattr(runtime.cloud_sync_mgr, "get_status", lambda: {})
    monkeypatch.setattr(runtime.arr_bridge, "get_ecosystem_status", AsyncMock(return_value={}))
    monkeypatch.setattr(runtime.arr_bridge, "get_status", AsyncMock(return_value={}))
    monkeypatch.setattr(runtime.multi_tracker, "get_status", AsyncMock(return_value={"trackers": {}}))
    runtime._failed_unlock_attempts.clear()

    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=runtime.app), base_url="http://dashboard.test")
    context = None
    page = None
    closed = False
    try:
        context = await browser.new_context(viewport={"width": 1280, "height": 900})
        page = await context.new_page()

        async def serve_session(route: Route) -> None:
            if closed:
                return
            parsed = urlparse(route.request.url)
            if parsed.hostname != "dashboard.test":
                await route.abort()
                return
            path_with_query = parsed.path + (f"?{parsed.query}" if parsed.query else "")
            headers = {"content-type": route.request.headers.get("content-type", "application/json")}
            if "x-csrf-token" in route.request.headers:
                headers["x-csrf-token"] = route.request.headers["x-csrf-token"]
            response = await client.request(
                route.request.method,
                path_with_query,
                content=route.request.post_data,
                headers=headers,
            )
            await route.fulfill(
                status=response.status_code,
                content_type=response.headers.get("content-type", "text/plain"),
                body=response.content,
            )

        await page.route("**/*", serve_session)
        await page.goto("http://dashboard.test/", wait_until="networkidle")

        unlock_status = await page.evaluate(
            """async () => {
                const res = await fetch('/api/admin/unlock', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({token: 'pw-phase1a-secret'}),
                });
                return res.status;
            }"""
        )
        assert unlock_status == 200
        assert client.cookies.get("admin_token") == "pw-phase1a-secret"
        assert await page.evaluate("async () => (await fetch('/api/health/recovery')).status") == 200

        login_status = await page.evaluate(
            """async () => {
                const res = await fetch('/api/account/login', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({username: 'pw-member', password: 'synthetic-password'}),
                });
                return res.status;
            }"""
        )
        assert login_status == 200
        assert client.cookies.get("admin_token") is None
        assert client.cookies.get("dashboard_session")

        await page.reload(wait_until="networkidle")
        me_payload = await page.evaluate("async () => (await fetch('/api/account/me')).json()")
        assert me_payload == {"username": "pw-member", "role": "member", "source": "local_account"}
        recovery_status = await page.evaluate("async () => (await fetch('/api/health/recovery')).status")
        assert recovery_status == 401
        await expect(page.locator("body")).to_contain_text("My account")
    finally:
        closed = True
        if page is not None:
            await page.unroute_all(behavior="ignoreErrors")
        if context is not None:
            await context.close()
        await client.aclose()


@pytest.mark.asyncio(loop_scope="session")
async def test_settings_sync_collection_toggle_and_reset_in_browser(admin_dashboard_page: Page, runtime) -> None:
    page = admin_dashboard_page
    await page.evaluate("openSettingsModal('trackers')")
    checkbox = page.locator("#settings-sync-collection-check")
    reset_btn = page.locator("#settings-sync-collection-reset-btn")
    source_el = page.locator("#settings-sync-collection-source")
    status_el = page.locator("#settings-sync-collection-status")

    await expect(checkbox).to_be_checked()
    await expect(source_el).to_contain_text("Effective: Enabled (.env SYNC_COLLECTION).")
    await expect(reset_btn).to_be_hidden()

    async with page.expect_response(lambda r: r.url.endswith("/api/settings") and r.request.method == "POST"):
        await checkbox.uncheck()

    await expect(checkbox).not_to_be_checked()
    await expect(source_el).to_contain_text("Effective: Disabled (dashboard override).")
    await expect(status_el).to_contain_text(
        "automatic collection adds disabled; queued collection items are held pending."
    )
    await expect(reset_btn).to_be_visible()
    await expect(page.locator("#dashboard-sync-collection-display")).to_have_text("Off")
    assert runtime.settings_mgr.is_sync_collection_enabled() is False

    async with page.expect_response(lambda r: r.url.endswith("/api/settings") and r.request.method == "POST"):
        await reset_btn.click()

    await expect(checkbox).to_be_checked()
    await expect(source_el).to_contain_text("Effective: Enabled (.env SYNC_COLLECTION).")
    await expect(reset_btn).to_be_hidden()
    await expect(page.locator("#dashboard-sync-collection-display")).to_have_text("On")
    assert runtime.settings_mgr.get_sync_collection_override() is None


@pytest.mark.asyncio(loop_scope="session")
async def test_setup_checklist_dismiss_persists_and_restores_in_browser(dashboard_page: Page) -> None:
    """Dismissing the onboarding checklist persists across reloads and can be restored when incomplete."""
    page = dashboard_page
    checklist = page.locator("#setup-checklist")
    restore_box = page.locator("#setup-checklist-restore")

    await page.wait_for_function("Array.isArray(allEvents)")
    await page.evaluate("""() => {
        localStorage.removeItem('omniscrobble_setup_checklist_dismissed');
        allEvents = [];
        renderRows(allEvents);
    }""")
    await expect(checklist).to_be_visible()
    await expect(restore_box).to_be_hidden()

    await page.locator("#setup-checklist-dismiss-btn").click()
    await expect(checklist).to_be_hidden()
    await expect(restore_box).to_be_visible()
    assert await page.evaluate("localStorage.getItem('omniscrobble_setup_checklist_dismissed')") == "true"

    await page.reload(wait_until="networkidle")
    await page.wait_for_function("Array.isArray(allEvents)")
    await page.evaluate("""() => {
        allEvents = [];
        renderRows(allEvents);
    }""")
    await expect(checklist).to_be_hidden()
    await expect(restore_box).to_be_visible()

    await page.locator("#setup-checklist-restore-btn").click()
    await expect(checklist).to_be_visible()
    await expect(restore_box).to_be_hidden()


@pytest.mark.asyncio(loop_scope="session")
async def test_settings_hub_backup_schedule_and_alert_toggles_in_browser(admin_dashboard_page: Page, runtime) -> None:
    """Settings Hub saves automated backup schedule and proactive alert toggles and updates System card."""
    page = admin_dashboard_page
    await page.evaluate("openSettingsModal('general')")

    enabled_box = page.locator("#settings-backup-schedule-enabled")
    interval_select = page.locator("#settings-backup-schedule-interval")
    await expect(enabled_box).to_be_visible()
    await expect(interval_select).to_be_visible()

    await enabled_box.check()
    await interval_select.select_option("12")

    await page.locator("#settings-tab-btn-notifications").click()
    stalled_box = page.locator("#settings-notif-queue-stalled-check")
    expiry_box = page.locator("#settings-notif-token-expiry-check")
    await expect(stalled_box).to_be_checked()
    await expect(expiry_box).to_be_checked()
    await stalled_box.uncheck()

    async with page.expect_event("load"):
        async with page.expect_response(
            lambda r: r.url.endswith("/api/settings") and r.request.method == "POST"
        ) as save_info:
            await page.locator("#settings-save-all-btn").click()
        save_response = await save_info.value
        assert save_response.status == 200

    assert runtime.settings_mgr.get_backup_schedule_settings() == {"enabled": True, "interval_hours": 12}
    assert runtime.settings_mgr.get_notifications(mask=True)["notify_on_queue_stalled"] is False

    await page.locator("#tab-diagnostics").click()
    await expect(page.locator("#backup-schedule-summary")).to_contain_text("Automated backups:")
    await expect(page.locator("#backup-schedule-summary")).to_contain_text("12h")


@pytest.mark.asyncio(loop_scope="session")
async def test_sse_live_activity_refresh_in_browser(browser: Browser, tmp_path: Path) -> None:
    """Enabling Auto-refresh connects to /api/stream and updates Activity live on SSE push."""
    config = owned_config(tmp_path)
    config.WEBHOOK_SECRET = "pw-sse-secret"
    app = create_production_app(config, version=APP_VERSION)
    runtime = app.state.runtime
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_config=None, log_level=None, lifespan="off")
    )
    server_task = asyncio.create_task(server.serve(sockets=[sock]))
    while not server.started:
        await asyncio.sleep(0.01)

    context = None
    page = None
    page_errors: list[str] = []
    try:
        context = await browser.new_context(
            viewport={"width": 1280, "height": 900},
            extra_http_headers={"x-webhook-secret": config.WEBHOOK_SECRET},
        )
        page = await context.new_page()
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        await page.goto(f"http://127.0.0.1:{port}/", wait_until="networkidle")
        await page.locator("#workspace-nav").wait_for(state="visible")
        await page.wait_for_function("document.documentElement.dataset.workspacesReady === 'true'")

        toggle = page.locator("#auto-refresh-toggle")
        await expect(toggle).to_be_visible()
        await expect(toggle).to_be_enabled()
        await toggle.scroll_into_view_if_needed()
        await toggle.check()
        badge = page.locator("#live-stream-badge")
        await expect(badge).to_be_visible()
        await expect(badge).to_have_text("● Live")

        media = ParsedMedia(
            event="media.scrobble",
            username="selits",
            title="Live SSE Premiere",
            year=2026,
            media_type="movie",
            progress=98.0,
            server_type="plex",
        )
        runtime.log_event(media, "scrobble", {"status": "ok", "synced_trackers": ["trakt"]})

        await expect(page.locator("#events-tbody")).to_contain_text("Live SSE Premiere")
        assert page_errors == []

        await page.locator("#auto-refresh-toggle").uncheck()
        await expect(badge).to_be_hidden()
    finally:
        if page is not None:
            await page.close()
        if context is not None:
            await context.close()
        server.should_exit = True
        await runtime.aclose()
        await asyncio.wait_for(server_task, timeout=5.0)


@pytest.mark.asyncio(loop_scope="session")
async def test_sse_fallback_to_polling_on_stream_error_in_browser(admin_dashboard_page: Page) -> None:
    """When /api/stream fails, the dashboard falls back to 30s polling without page errors."""
    page = admin_dashboard_page
    page_errors: list[str] = []
    page.on("pageerror", lambda err: page_errors.append(str(err)))

    async def fail_stream(route: Route) -> None:
        await route.fulfill(status=502, content_type="text/plain", body="bad gateway")

    await page.route("**/api/stream*", fail_stream)
    try:
        await page.locator("#tab-operations").click()
        toggle = page.locator("#auto-refresh-toggle")
        badge = page.locator("#live-stream-badge")
        await expect(toggle).to_be_visible()
        await expect(toggle).to_be_enabled()
        await toggle.scroll_into_view_if_needed()
        await toggle.check()
        await expect(badge).to_be_visible()
        await expect(badge).to_have_text("Polling (30s)")
        assert page_errors == []
    finally:
        await page.evaluate("""() => {
            const toggle = document.getElementById('auto-refresh-toggle');
            if (toggle && toggle.checked) toggle.click();
            localStorage.removeItem('omniscrobble_auto_refresh');
            localStorage.removeItem('plex_trakt_auto_refresh');
        }""")
        await page.unroute("**/api/stream*", fail_stream)


@pytest.mark.asyncio(loop_scope="session")
async def test_sse_disabled_in_demo_mode_in_browser(dashboard_page: Page) -> None:
    """Demo mode keeps auto-refresh local and never opens /api/stream."""
    page = dashboard_page
    stream_requests: list[str] = []

    def on_req(req) -> None:
        if "/api/stream" in req.url:
            stream_requests.append(req.url)

    page.on("request", on_req)
    try:
        toggle = page.locator("#auto-refresh-toggle")
        await toggle.check()
        state = await page.evaluate("window.OmniscrobbleModules['./stream.js'].getLiveStreamState()")
        assert state["enabled"] is True
        assert state["connected"] is False
        assert state["polling"] is True
        assert stream_requests == []
    finally:
        page.remove_listener("request", on_req)
        await page.evaluate("""() => {
            const toggle = document.getElementById('auto-refresh-toggle');
            if (toggle && toggle.checked) toggle.click();
            localStorage.removeItem('omniscrobble_auto_refresh');
            localStorage.removeItem('plex_trakt_auto_refresh');
        }""")


@pytest.mark.asyncio(loop_scope="session")
async def test_settings_hub_session_polling_in_browser(admin_dashboard_page: Page, runtime) -> None:
    """Settings Hub saves session polling fallback toggle, interval, and server selection."""
    page = admin_dashboard_page
    original = runtime.settings_mgr.get_session_polling_settings()
    try:
        await page.evaluate("openSettingsModal('servers')")

        enabled_box = page.locator("#settings-session-polling-enabled")
        interval_input = page.locator("#settings-session-polling-interval")
        plex_box = page.locator("#settings-session-polling-plex")
        jellyfin_box = page.locator("#settings-session-polling-jellyfin")
        emby_box = page.locator("#settings-session-polling-emby")
        status_el = page.locator("#settings-session-polling-status")

        await expect(enabled_box).to_be_visible()
        await expect(enabled_box).not_to_be_checked()
        await expect(interval_input).to_have_value("20")
        await expect(status_el).to_contain_text("Disabled")

        await enabled_box.check()
        await interval_input.fill("15")
        await jellyfin_box.uncheck()
        await expect(plex_box).to_be_checked()
        await expect(emby_box).to_be_checked()

        async with page.expect_event("load"):
            async with page.expect_response(
                lambda r: r.url.endswith("/api/settings") and r.request.method == "POST"
            ) as save_info:
                await page.locator("#settings-save-all-btn").click()
            save_response = await save_info.value
            assert save_response.status == 200

        assert runtime.settings_mgr.get_session_polling_settings() == {
            "enabled": True,
            "interval_seconds": 15,
            "servers": {"plex": True, "jellyfin": False, "emby": True},
        }

        await page.evaluate("openSettingsModal('servers')")
        await expect(page.locator("#settings-session-polling-enabled")).to_be_checked()
        await expect(page.locator("#settings-session-polling-interval")).to_have_value("15")
        await expect(page.locator("#settings-session-polling-jellyfin")).not_to_be_checked()
        await expect(page.locator("#settings-session-polling-status")).to_contain_text("Enabled (every 15s).")
    finally:
        runtime.settings_mgr.update_session_polling_settings(original)


@pytest.mark.asyncio(loop_scope="session")
async def test_settings_hub_failure_alerts_and_incidents_in_browser(admin_dashboard_page: Page, runtime) -> None:
    """Failure Alerts controls persist across save/reload, preview policy, and render on mobile without overflow."""
    page = admin_dashboard_page
    original = runtime.settings_mgr.get_notifications(mask=False)
    try:
        await page.evaluate("openSettingsModal('notifications')")
        section = page.locator("#settings-failure-alerts-section")
        await expect(section).to_be_visible()
        await expect(section).to_contain_text("Turning off alerts does not stop synchronization.")

        quota_select = page.locator("#settings-fa-cat-collection_quota")
        simkl_override = page.locator("#settings-fa-trk-simkl")
        await expect(quota_select).to_have_value("first_incident")

        await quota_select.select_option("off")
        await simkl_override.select_option("off")
        await expect(page.locator("#settings-fa-trk-simkl-effective")).to_contain_text("narrowed to off")

        async with page.expect_event("load"):
            async with page.expect_response(
                lambda r: r.url.endswith("/api/settings") and r.request.method == "POST"
            ) as save_info:
                await page.locator("#settings-save-all-btn").click()
            assert (await save_info.value).status == 200

        await page.evaluate("openSettingsModal('notifications')")
        await expect(page.locator("#settings-fa-cat-collection_quota")).to_have_value("off")
        await expect(page.locator("#settings-fa-trk-simkl")).to_have_value("off")

        await page.locator("#settings-fa-preview-category").select_option("collection_quota")
        await page.locator("#settings-fa-preview-tracker").select_option("trakt")
        async with page.expect_response(
            lambda r: r.url.endswith("/api/notifications/preview-route") and r.request.method == "POST"
        ):
            await page.locator("#settings-fa-preview-btn").click()
        await expect(page.locator("#settings-fa-preview-output")).to_contain_text("Suppressed (off)")

        await page.locator("#settings-fa-reset-overrides-btn").click()
        await expect(page.locator("#settings-fa-trk-simkl")).to_have_value("inherit")

        # Verify System workspace Alert Incidents card loads cleanly
        await page.evaluate("closeSettingsModal(); switchWorkspace('diagnostics');")
        await expect(page.locator("#card-notification-incidents")).to_be_visible()
        await expect(page.locator("#notification-incidents-summary")).to_contain_text("Open incidents:")
    finally:
        runtime.settings_mgr.update_notifications(original)


@pytest.mark.asyncio(loop_scope="session")
async def test_activity_fix_match_modal_in_browser(admin_dashboard_page: Page, runtime) -> None:
    """Admin can open Fix Match on a failed/partial activity row, search catalog, pick IDs, and re-send."""
    page = admin_dashboard_page
    original_events = list(runtime.recent_events)
    captured_requests: list[dict] = []

    async def handle_search(route):
        await route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(
                {
                    "results": [
                        {
                            "type": "show",
                            "show": {
                                "title": "Friday Night Lights",
                                "year": 2006,
                                "ids": {"imdb": "tt0758745", "tmdb": 2178, "tvdb": 79480},
                            },
                        }
                    ]
                }
            ),
        )

    async def handle_manual(route):
        captured_requests.append(json.loads(route.request.post_data or "{}"))
        await route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(
                {
                    "status": "success",
                    "action": "watched",
                    "source_event_id": "pw-fix-evt-1",
                    "source_event_updated": True,
                    "result": {"synced_trackers": ["simkl"]},
                }
            ),
        )

    try:
        runtime.recent_events.clear()
        runtime.recent_events.append(
            {
                "event_id": "pw-fix-evt-1",
                "operation_id": "pw-fix-evt-1",
                "timestamp": "2026-12-20 18:17:17",
                "user": "viewer",
                "server": "plex",
                "event": "media.scrobble",
                "action": "mark_watched",
                "title": "Friday Night Lights S01E11 - Nevermind",
                "type": "episode",
                "show_title": "Friday Night Lights",
                "progress": "100.0%",
                "result_status": "error",
                "delivery_status": "partial",
                "tracker_delivery": {"trakt": "success", "simkl": "failed"},
                "media_payload": {
                    "media_type": "episode",
                    "title": "Nevermind",
                    "show_title": "Friday Night Lights",
                    "year": 2007,
                    "season": 1,
                    "episode": 11,
                    "ids": {"imdb": "tt0937345"},
                },
            }
        )

        await page.route("**/api/search**", handle_search)
        await page.route("**/api/scrobble/manual**", handle_manual)
        await page.evaluate("switchWorkspace('activity'); fetchEvents();")
        fix_btn = page.locator("#events-tbody button:has-text('Fix Match')").first
        await expect(fix_btn).to_be_visible()
        await fix_btn.click()

        modal = page.locator("#fix-match-modal")
        await expect(modal).to_be_visible()
        await expect(page.locator("#fix-match-trk-simkl")).to_be_checked()
        await expect(page.locator("#fix-match-trk-trakt")).not_to_be_checked()
        await expect(page.locator("#fix-match-watched-at")).to_have_value("2026-12-20 18:17:17")

        await page.locator("#fix-match-modal button:has-text('Search')").click()
        use_btn = page.locator("#fix-match-search-results button:has-text('Use')").first
        await expect(use_btn).to_be_visible()
        await use_btn.click()

        await expect(page.locator("#fix-match-year")).to_have_value("2006")
        await expect(page.locator("#fix-match-imdb")).to_have_value("tt0758745")
        await expect(page.locator("#fix-match-tvdb")).to_have_value("79480")

        async with page.expect_response(
            lambda r: "/api/scrobble/manual" in r.url and r.request.method == "POST"
        ) as resp_info:
            await page.locator("#fix-match-submit-btn").click()
        assert (await resp_info.value).status == 200
        assert len(captured_requests) == 1
        sent = captured_requests[0]
        assert sent["source_event_id"] == "pw-fix-evt-1"
        assert sent["watched_at"] == "2026-12-20 18:17:17"
        assert sent["show_year"] == 2006
        assert sent["show_ids"] == {"imdb": "tt0758745", "tmdb": 2178, "tvdb": 79480}
        assert sent["trackers"] == ["simkl"]
    finally:
        await page.unroute("**/api/search**")
        await page.unroute("**/api/scrobble/manual**")
        runtime.recent_events.clear()
        runtime.recent_events.extend(original_events)


@pytest.mark.asyncio(loop_scope="session")
async def test_incognito_v2_tabs_custom_duration_rules_and_schedules(
    admin_dashboard_page: Page, runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify Incognito V2 custom duration, permanent rules, recurring schedules, and 320px layout."""
    from unittest.mock import AsyncMock

    page = admin_dashboard_page
    monkeypatch.setattr(
        runtime.trakt,
        "search_media",
        AsyncMock(
            return_value=[
                {
                    "type": "show",
                    "show": {
                        "title": "Breaking Bad",
                        "year": 2008,
                        "ids": {"imdb": "tt0903747", "tmdb": 1396},
                    },
                }
            ]
        ),
    )
    monkeypatch.setattr(runtime.anilist, "search_anime", AsyncMock(return_value=None))

    await page.set_viewport_size({"width": 320, "height": 740})
    await page.locator("#incognito-status-button").click()
    dialog = page.get_by_role("dialog", name="Incognito", exact=True)
    await expect(dialog).to_be_visible()

    # Custom duration pause (90 min) & resume
    await dialog.get_by_label("Pause duration").select_option("custom")
    await expect(page.locator("#incognito-custom-minutes")).to_be_visible()
    await page.locator("#incognito-custom-minutes").fill("90")
    async with page.expect_response("**/api/incognito/enable") as enable_resp:
        await dialog.get_by_role("button", name="Pause tracking").click()
    assert (await enable_resp.value).status == 200
    await expect(page.locator("#incognito-current-status")).to_contain_text("remaining")
    bounds = await dialog.bounding_box()
    assert bounds is not None and bounds["x"] >= 0 and bounds["x"] + bounds["width"] <= 320

    await dialog.get_by_role("button", name="Resume tracking").click()
    await expect(page.locator("#incognito-current-status")).to_have_text("Global tracking is active.")

    # Exclusions tab: search, create series rule, pause/resume, delete
    await page.locator("#incognito-tab-exclusions").click()
    await expect(page.locator("#incognito-pane-exclusions")).to_be_visible()
    bounds = await dialog.bounding_box()
    assert bounds is not None and bounds["x"] >= 0 and bounds["x"] + bounds["width"] <= 320

    await page.locator("#incognito-search-input").fill("Breaking Bad")
    await page.locator("#incognito-search-button").click()
    exclude_btn = page.locator("#incognito-search-results button:has-text('Exclude entire series')")
    await expect(exclude_btn).to_be_visible()
    await exclude_btn.click()
    await expect(page.locator("#incognito-rules-list")).to_contain_text("Breaking Bad (2008)")
    await expect(page.locator("#incognito-tab-exclusions")).to_have_text("Exclusions (1)")

    await page.locator("#incognito-rules-list button:has-text('Pause rule')").click()
    await expect(page.locator("#incognito-tab-exclusions")).to_have_text("Exclusions")
    await page.locator("#incognito-show-inactive").check()
    await expect(page.locator("#incognito-rules-list button:has-text('Resume rule')")).to_be_visible()
    await page.locator("#incognito-rules-list button:has-text('Remove')").click()
    await expect(page.locator("#incognito-rules-list")).to_contain_text("No saved exclusion rules yet.")

    # Schedules tab: overnight window preview, create, toggle, delete
    await page.locator("#incognito-tab-schedules").click()
    await expect(page.locator("#incognito-pane-schedules")).to_be_visible()
    bounds = await dialog.bounding_box()
    assert bounds is not None and bounds["x"] >= 0 and bounds["x"] + bounds["width"] <= 320

    await expect(page.locator("#incognito-sched-preview")).to_contain_text("Overnight window")
    await page.locator("#incognito-sched-name").fill("Late Night")
    await page.locator("#incognito-sched-tz").fill("UTC")
    await page.locator("#incognito-sched-create-button").click()
    await expect(page.locator("#incognito-schedules-list")).to_contain_text("Late Night")
    await page.locator("#incognito-schedules-list button:has-text('Disable')").click()
    await expect(page.locator("#incognito-schedules-list button:has-text('Enable')")).to_be_visible()
    await page.locator("#incognito-schedules-list button:has-text('Delete')").click()
    await expect(page.locator("#incognito-schedules-list")).to_contain_text("No recurring schedules configured.")


@pytest.mark.asyncio(loop_scope="session")
async def test_multi_tracker_hub_cards_do_not_truncate_or_overflow(browser: Browser) -> None:
    """Verify static demo Multi-Tracker Hub cards never truncate titles or overflow the grid."""
    demo_url = (Path(__file__).resolve().parent.parent / "docs" / "index.html").as_uri()
    for width, height in ((1280, 900), (390, 844)):
        context = await browser.new_context(viewport={"width": width, "height": height})
        page = await context.new_page()
        try:
            await page.goto(demo_url, wait_until="domcontentloaded")
            await page.locator("#tab-trackers").click()
            cards = page.locator("#hub-trackers-grid .hub-tracker-item")
            await expect(cards).to_have_count(6)
            issues = await page.evaluate("""() => {
                const grid = document.getElementById('hub-trackers-grid');
                if (!grid) return ['missing #hub-trackers-grid'];
                const gridRect = grid.getBoundingClientRect();
                const problems = [];
                for (const card of grid.querySelectorAll('.hub-tracker-item')) {
                    const cardRect = card.getBoundingClientRect();
                    if (cardRect.left < gridRect.left - 1 || cardRect.right > gridRect.right + 1) {
                        problems.push(`card overflow: ${card.textContent.trim().slice(0, 30)}`);
                    }
                    const titleEl = card.querySelector(
                        ':scope > div:first-child > div:first-child > div > div:first-child'
                    );
                    const badgeEl = card.querySelector(':scope > div:last-child > span:first-child');
                    if (!titleEl || !badgeEl) {
                        problems.push(`missing title or badge in ${card.textContent.trim().slice(0, 30)}`);
                        continue;
                    }
                    if (titleEl.scrollWidth > titleEl.clientWidth + 1) {
                        const label = titleEl.textContent.trim();
                        problems.push(`title truncated: "${label}" (${titleEl.scrollWidth} > ${titleEl.clientWidth})`);
                    }
                    const titleRect = titleEl.getBoundingClientRect();
                    const badgeRect = badgeEl.getBoundingClientRect();
                    if (badgeRect.top < titleRect.bottom - 1) {
                        problems.push(`badge overlaps title row for "${titleEl.textContent.trim()}"`);
                    }
                }
                return problems;
            }""")
            assert issues == [], f"Viewport {width}x{height} layout issues: {issues}"
        finally:
            await context.close()


@pytest.mark.asyncio(loop_scope="session")
async def test_activity_grouping_action_labels_and_status_counts(dashboard_page: Page) -> None:
    """Group consecutive same-title events, format manual actions, and filter queued/failed accurately."""
    page = dashboard_page
    await page.evaluate("""() => {
        window.renderRows([
            {
                event_id: 'ev-1', timestamp: '2027-01-01 23:11:04', title: 'Challengers (2024)',
                type: 'movie', user: 'selits', server: 'plex', action: 'scrobble_start',
                progress: '31.4%', result_status: 'ok', delivery_status: 'success',
                tracker_delivery: { trakt: 'success' },
            },
            {
                event_id: 'ev-2', timestamp: '2027-01-01 23:10:22', title: 'Challengers (2024)',
                type: 'movie', user: 'selits', server: 'plex', action: 'scrobble_stop',
                progress: '95.0%', result_status: 'failed', delivery_status: 'failed',
                tracker_delivery: { trakt: 'failed' },
                media_payload: { media_type: 'movie', title: 'Challengers', year: 2024 },
            },
            {
                event_id: 'ev-3', timestamp: '2027-01-01 22:00:00', title: 'Deferred Movie (2025)',
                type: 'movie', user: 'selits', server: 'plex', action: 'mark_watched',
                progress: '95.0%', result_status: 'deferred', delivery_status: 'deferred',
                tracker_delivery: { trakt: 'deferred' },
            },
            {
                event_id: 'ev-4', timestamp: '2027-01-01 21:00:00', title: 'Cowatch Queued (2025)',
                type: 'movie', user: 'selits', server: 'plex', action: 'mark_watched',
                progress: '100.0%', result_status: 'ok', delivery_status: 'success',
                tracker_delivery: { trakt: 'success' },
                cowatch_status: { status: 'queued' },
            },
            {
                event_id: 'ev-5', timestamp: '2027-01-01 20:00:00', title: 'Cowatch Failed (2025)',
                type: 'movie', user: 'selits', server: 'plex', action: 'scrobble_stop',
                progress: '100.0%', result_status: 'ok', delivery_status: 'success',
                tracker_delivery: { trakt: 'success' },
                cowatch_status: { status: 'failed' },
            },
            {
                event_id: 'ev-6', timestamp: '2027-01-01 19:00:00', title: 'Manual Done (2025)',
                type: 'movie', user: 'selits', server: 'plex', action: 'manual_scrobble',
                progress: '100.0%', result_status: 'success', delivery_status: 'success',
                tracker_delivery: { trakt: 'success' },
            },
        ]);
    }""")

    # Default view is Grouped: 5 distinct titles (6 raw events)
    await expect(page.locator("#events-tbody .activity-row")).to_have_count(5)
    await expect(page.locator("#events-page-info")).to_contain_text("5 titles (6 events)")
    toggle = page.locator("#events-tbody .activity-group-toggle").first
    await expect(toggle).to_contain_text("+1 more · 1 failed")
    assert "has-failed" in (await toggle.get_attribute("class") or "")
    group_id = await toggle.get_attribute("aria-controls")
    assert group_id
    await expect(page.locator(f"#{group_id}")).to_be_hidden()
    await toggle.click()
    await expect(page.locator(f"#{group_id}")).to_be_visible()
    await expect(page.locator(f"#{group_id} button:has-text('Fix Match')")).to_have_count(1)
    await expect(page.locator(f"#{group_id} .activity-status-failed")).to_have_count(1)

    # Clean manual scrobble renders formatted action label + success badge
    manual_row = page.locator("#events-tbody .activity-row").filter(has_text="Manual Done (2025)")
    await expect(manual_row.locator(".activity-action")).to_have_text("manual (100.0%)")
    await expect(manual_row.locator(".activity-status-success")).to_have_text("✓ Scrobbled")

    # Non-overlapping counts: Success excludes failed and queued co-watch events
    await expect(page.locator('[data-status-count="all"]')).to_have_text("(6)")
    await expect(page.locator('[data-status-count="success"]')).to_have_text("(2)")
    await expect(page.locator('[data-status-count="queued"]')).to_have_text("(2)")
    await expect(page.locator('[data-status-count="failed"]')).to_have_text("(2)")

    # Filter In Queue -> 2 rows
    await page.locator(".activity-filter-chip[onclick*=\"setActivityFilter('status', 'queued'\"]").click()
    await expect(page.locator("#events-tbody .activity-row")).to_have_count(2)

    # Filter Failed -> 2 rows
    await page.locator(".activity-filter-chip[onclick*=\"setActivityFilter('status', 'failed'\"]").click()
    await expect(page.locator("#events-tbody .activity-row")).to_have_count(2)
    await expect(page.locator("#events-tbody")).to_contain_text("Challengers (2024)")
    await expect(page.locator("#events-tbody")).to_contain_text("Cowatch Failed (2025)")

    # Switch back to Any status + All events -> 6 rows, persisted in localStorage across reload
    await page.locator(".activity-filter-chip[onclick*=\"setActivityFilter('status', 'all'\"]").click()
    await page.locator(".activity-filter-chip[onclick*=\"setActivityFilter('view', 'all'\"]").click()
    await expect(page.locator("#events-tbody .activity-row")).to_have_count(6)
    await page.reload(wait_until="domcontentloaded")
    await expect(page.locator(".activity-filter-chip[onclick*=\"setActivityFilter('view', 'all'\"]")).to_have_attribute(
        "aria-pressed", "true"
    )
