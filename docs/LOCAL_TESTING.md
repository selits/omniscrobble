# Local Testing & Verification Guide

This guide details how to set up a local development environment for **Omniscrobble**, simulate media server webhooks from Plex, Jellyfin, Emby, Sonarr, and Radarr without needing live media playback, and run automated quality gates before submitting pull requests.

---

## 1. Quick Setup & Environment

### 1.1 Python Virtual Environment

Omniscrobble requires Python 3.12+. CI is configured for Python 3.12–3.14, with the full browser, ESLint, Markdown, and coverage checks on Python 3.13; use 3.13 for parity with CI and Docker. Create and activate a local virtual environment:

```bash
# Clone the repository
git clone https://github.com/selits/omniscrobble.git
cd omniscrobble

# Create virtual environment
python3.13 -m venv .venv
source .venv/bin/activate

# Install the hashed runtime lock and test dependencies
pip install --require-hashes -r requirements.txt
pip install -r requirements-dev.txt
```

`requirements.in` contains runtime dependency ranges. `requirements.txt` is the
hashed runtime lock used by Docker and production installs. After changing a
runtime range, install pip-tools 7.7.0 in a Python 3.12 environment and
regenerate the lock:

```bash
python -m pip install pip-tools==7.7.0
pip-compile --generate-hashes --output-file requirements.txt requirements.in
```

Use `--upgrade` for an intentional full dependency refresh.

Use a development checkout. `tests/conftest.py` runs before application imports,
disables dotenv loading, clears application environment values and redirects
state paths to temporary storage. External DNS/TCP connections are rejected;
an attempted unmocked call fails the test even if its exception was caught.
The async `runtime` fixture owns a complete app and independent storage for each
test. `isolated_settings` returns that graph's settings directly. Transport factories and async delays are explicit
construction inputs. Do not copy production tokens or
data into test fixtures, and run pytest in a fresh process with no pre-imported
application configuration.

For new construction tests, use `app.composition.build_services` with a config
whose runtime paths all point inside `tmp_path`. Each graph receives its own
settings, encryption context, accounts, queue and partner token directory. Close
it with `await services.aclose()` in `finally`. Inject a clock for playback,
echo-suppression and notification cooldown assertions. Complete-app tests use
`app.application.create_production_app` and close `app.state.runtime` in `finally`.
Patch the runtime or its injected services. Each complete app owns route handlers,
activity, statistics, caches, metrics, logs and worker references. Request tests use this graph directly, without rebinding default-app consumers.
The old session app/settings adapter has been removed.

`tests/test_import_safety.py` also runs fresh subprocesses beside synthetic
pre-existing state. It rejects private-state access, client construction and
dotenv calls while importing every library module. A complete app with explicit
configuration must leave source storage and lazy legacy defaults unused. Separate
checks cover deliberate dotenv loading, environment precedence and compatibility
bindings at default startup. The default ASGI entrypoint intentionally constructs
its runtime; library imports leave initialization to their caller.

`tests/test_construction_failures.py` injects failures during late graph assembly,
controller clocks, route registration and log initialization. It checks that owned
handlers/descriptors close, original errors survive cleanup failures, and an
injected graph and a running app retain their clients, workers and bindings. It
also rejects HTTP session construction throughout synchronous factory calls and
unused shutdown, and verifies lazy tracker-session reuse and caller ownership.

Run `.venv/bin/pytest --test-order-seed=0` or
`.venv/bin/pytest --test-order-seed=20261130` to shuffle all collected cases
reproducibly, including browser parameterizations. Omit the option for normal
collection order. CI uses the latter seed; the local quality runner uses seed `0`.
Each browser case uses the same test-owned runtime as its page fixture. Default
entrypoint compatibility checks remain explicit; they are not the request tests'
application instance.

Use an epoch-seconds callable with `create_production_app(..., clock=...)` to
control domain time. It propagates through session expiry/throttling, queue
leases/pruning, history, watch lists, automation, analytics/digests, synchronization
telemetry and relevant tracker clients/partner clients. Tests advance fake time
for deadlines and await owned task chains for dispatch completion. See
`tests/test_service_clocks.py`; default service behavior still uses system time.
`transport_factory=lambda: httpx.MockTransport(handler)` routes all owned outbound
sessions through explicit mocked I/O, including partner and temporary clients.
`sleep=...` controls retry/startup/worker delays. Use event-gated cancellable waits
for worker tests and recording waits for finite retries. Sessions are lazy and
close with their owner; injected HTTP clients stay caller-owned. The default
transport and delay preserve production behavior. See `tests/test_transport_injection.py`.

### 1.2 Browser UI Tests

The Playwright suite exercises the rendered dashboard in Chromium, Firefox, and WebKit at phone, tablet, desktop, and short landscape sizes. It also scans the dashboard with axe-core and exercises watch-list CRUD and import flows against an isolated temporary data file. Install the JavaScript test dependency and browsers once, then run the browser checks:

```bash
.venv/bin/python -m playwright install chromium firefox webkit
npm ci
npm run lint:js
.venv/bin/pytest tests/test_dashboard_playwright.py -v
```

`npm ci` installs dev-only JavaScript tooling (`axe-core` for Playwright accessibility scans and `eslint` for `npm run lint:js` against `app/static/dashboard_modules/`); normal Python/Docker production deployments do not require Node.js.

The regular CI workflow runs `quality`, `unit` (Python 3.12–3.14), and parallel `browser` jobs (installing axe-core and each engine—Chromium, Firefox, WebKit—separately on Python 3.13) before the final `test` gatekeeper job. Each engine reuses a single browser process across the session while isolating every test inside a fresh `BrowserContext`. Layout and accessibility cases load the demo dashboard; watch-list write flows use a temporary file so local user data is not touched. Locally, cases for browsers that are missing or cannot launch because the operating system lacks their dependencies are skipped with a reason, and you can target specific engines with `PLAYWRIGHT_BROWSERS=chromium` (or a comma-separated list).

Install only the browser engine you need while developing; install all three before checking the full UI matrix. Playwright's browser binaries must match the installed Python package, so use its installer rather than downloading a browser manually. On Linux, add `--with-deps` if the browser launches fail because operating-system libraries are missing. See the [Playwright browser installation guide](https://playwright.dev/python/docs/browsers) for platform-specific details.

For a quick iteration, run the focused test file or one test node instead of the full suite:

```bash
.venv/bin/pytest tests/test_result_normalizer.py -q
PLAYWRIGHT_BROWSERS=chromium .venv/bin/pytest tests/test_dashboard_playwright.py -q
.venv/bin/pytest 'tests/test_dashboard_playwright.py::test_settings_modal_traps_and_returns_keyboard_focus[chromium]' -q
```

### 1.3 Local Configuration (`.env`)

Copy the example configuration or create a minimal `.env`:

```bash
cp .env.example .env
```

For purely local testing, Omniscrobble will run safely with defaults. If testing with authentication or protected endpoints, configure `WEBHOOK_SECRET` in your `.env`.

### 1.4 Running the Local Server

Start the FastAPI application with Uvicorn:

```bash
.venv/bin/uvicorn app.main:app --port 8000 --host 127.0.0.1 --no-proxy-headers
```

Once running:

- **Interactive Dashboard**: [http://localhost:8000](http://localhost:8000)
- **OpenAPI / Swagger Docs**: [http://localhost:8000/docs](http://localhost:8000/docs)
- **Health Check**: [http://localhost:8000/health](http://localhost:8000/health)

---

## 2. Webhook Simulator CLI (`scripts/simulate_webhook.py`)

The Webhook Simulator crafts and dispatches realistic media server payloads to Omniscrobble's webhook endpoints. This allows testing ingestion, scrobbling, ratings, anime detection, and multi-tracker dispatch without waiting for physical media server playback.

### 2.1 Basic Usage

```bash
# Run simulator
.venv/bin/python scripts/simulate_webhook.py --server <server> --scenario <scenario> [options]
```

Or make it executable:

```bash
./scripts/simulate_webhook.py --server plex --scenario movie-finish
```

### 2.2 Supported Media Servers & Presets

| Server | Endpoint | Common Scenarios |
| :--- | :--- | :--- |
| `plex` | `/webhook` | `movie-start`, `movie-pause`, `movie-finish`, `episode-start`, `episode-finish`, `rate-movie`, `rate-episode` |
| `jellyfin` | `/webhook/jellyfin` | `movie-start`, `movie-pause`, `movie-finish`, `episode-start`, `episode-finish`, `rate` |
| `emby` | `/webhook/emby` | `movie-start`, `movie-pause`, `movie-finish`, `episode-start`, `episode-finish`, `rate` |
| `sonarr` | `/sonarr` | `download`, `test` |
| `radarr` | `/radarr` | `download`, `test` |

### 2.3 CLI Flags & Options

- `--server`: Target server (`plex`, `jellyfin`, `emby`, `sonarr`, `radarr`, default: `plex`).
- `--scenario`: Playback or action scenario (`movie-finish`, `episode-start`, `download`, etc.).
- `--title`: Custom title for the movie or episode (e.g. `"Inception"`, `"Ozymandias"`).
- `--show`: Show title for TV episodes (e.g. `"Severance"`, `"Breaking Bad"`).
- `--season`: TV season number (default: `1`).
- `--episode`: TV episode number (default: `1`).
- `--year`: Release year (e.g. `2024`).
- `--rating`: Rating value between 1 and 10 for rating scenarios (default: `10`).
- `--progress`: Playback completion percentage (0.0 to 100.0, default: `100.0`).
- `--user`: Username reported in the payload (default: `selits`).
- `--url`: Omniscrobble base URL (default: `http://localhost:8000`).
- `--token`: Webhook secret token for protected instances (`?token=<token>`).
- `--dry-run`: Output the generated payload without sending the HTTP request.
- `--verbose`, `-v`: Display full response bodies and headers.

### 2.4 Simulation Examples

#### Plex Movie Completion Scrobble

```bash
./scripts/simulate_webhook.py --server plex --scenario movie-finish --title "Dune: Part Two" --year 2024
```

#### Jellyfin Episode Playback Start

```bash
./scripts/simulate_webhook.py --server jellyfin --scenario episode-start --show "Severance" --season 2 --episode 1
```

#### Emby Rating (10/10)

```bash
./scripts/simulate_webhook.py --server emby --scenario rate-movie --title "Oppenheimer" --year 2023 --rating 10
```

#### Sonarr Download Ingestion

```bash
./scripts/simulate_webhook.py --server sonarr --scenario download --show "Lanterns" --season 1 --episode 1
```

#### Radarr Movie Acquisition

```bash
./scripts/simulate_webhook.py --server radarr --scenario download --title "Gladiator II" --year 2024
```

#### Inspect Payload with Dry Run

```bash
./scripts/simulate_webhook.py --server plex --scenario episode-finish --show "The Bear" --season 3 --episode 1 --dry-run
```

---

## 3. Local Quality Gate Runner (`scripts/test_local.sh`)

Omniscrobble includes a one-command local quality gate runner. CI additionally runs the dependency audit and full three-browser matrix:

```bash
./scripts/test_local.sh
```

### 3.1 Quality Gates Executed

1. **Gate 1: Git Privacy Verification**
   - Asserts that `git config user.email` is set to the GitHub privacy email (`selits@users.noreply.github.com`).
2. **Gate 2: State Isolation**
   - Verifies that no sensitive files (`.env`, `trakt_tokens.json`, `data/`) are tracked by git.
3. **Gate 3: Dashboard Bundle and Python Quality**
   - Checks that `app/static/dashboard.js` matches the ordered source modules. CI runs the same check before pytest; the dashboard demo test verifies that checked-in GitHub Pages JavaScript and CSS match application assets.
   - Runs `scripts/check_quality.py` to reject new Ruff diagnostics while retaining explicit legacy debt, checks formatting of the new quality tooling, and runs the scoped strict mypy check. See [the developer guide](../DEVELOPMENT.md#4-quality-gates--verification) for baseline review, type scope and update commands.
4. **Gate 4: Unit and Browser Tests**
   - Runs `.venv/bin/pytest -v --cov=app --cov-report=term-missing` across the entire test suite. All tests must pass with 0 failures. Application statement coverage must reach 76%; the response normalizer must reach 90%.
5. **Gate 5: Secret Scanning (Gitleaks)**
   - Runs `gitleaks detect` across repository commits using Docker or local binary to block accidental credential leaks.
6. **Gate 6: Static Demo Generation**
   - The dashboard demo test generates into a temporary directory and verifies `docs/index.html` remains a valid standalone live preview.
7. **Gate 7: Markdown Lint**
   - Runs `scripts/lint_markdown.sh` to check project documentation.

CI runs `pip-audit` against both the hashed runtime lock (`requirements.txt`) and development tools (`requirements-dev.txt`). The Docker image installs only the runtime lock with hash verification enabled.

CI runs on every pushed branch and on pull requests targeting `main`. Its
Ruff baseline uses a 120-character line limit; the initial CQ0 scan used Ruff's
default 88-character limit and a narrower directory scope, so their diagnostic
totals are not directly comparable.

---

## 4. Git Pre-Commit Hook Installation

To prevent accidental commits that break tests or leak credentials, install the pre-commit hook:

```bash
cp scripts/pre-commit-hook.sh .git/hooks/pre-commit
chmod +x .git/hooks/pre-commit
```

The hook automatically runs unit tests and secret scanning before every `git commit`.

---

## 5. Security & Privacy Rules

When testing and contributing to Omniscrobble:

- **Never commit real credentials**: Do not commit media server hostnames, tokens, API keys, or personal email addresses.
- **Always use generic placeholders**: `<your-server-ip-or-domain>`, `<PORT>`, `your_trakt_client_id_here`.
- **Feature Branches**: Never commit directly to `main`. Always create a dedicated branch (`feature/...`, `fix/...`, `docs/...`).

---

## 6. Testing Tiers & Live Verification Status

To ensure complete transparency regarding test coverage, Omniscrobble categorizes all supported integrations into two distinct tiers:

### 6.1 Tier 1: Verified (Live Production)

These services are part of the maintainer's active homelab setup. They have been verified against real, live accounts and real media hardware:

| Platform | Verification Scope | Testing Method |
| :--- | :--- | :--- |
| **Plex** | Webhook ingestion, playback progress, rating sync, two-way library diffs | Live media server webhooks & daily scrobbling |
| **Trakt.tv** | OAuth device flow, scrobble dispatch, ratings, watchlist, collection sync | Live Trakt API v2 with production OAuth tokens |
| **Simkl** | OAuth device flow, simultaneous scrobble, rating sync, full sync | Live Simkl API with production OAuth tokens |
| **Sonarr & Radarr** | Trakt Watchlist auto-acquisition, download webhooks, co-watch autocomplete | Live instances with production API keys |

### 6.2 Tier 2: Community Beta (Unit-Tested & Simulated)

These services are built against official platform API specifications and tested with focused unit and integration modules under `tests/`, using mocked HTTP responses and synthetic webhook simulator payloads (`scripts/simulate_webhook.py`). **They have not yet been live-tested with active user accounts in production**:

| Platform | Capability | Testing Status |
| :--- | :--- | :--- |
| **Jellyfin** | Webhook ingestion, scrobbles, ratings | Unit-tested & simulated via `simulate_webhook.py --server jellyfin` |
| **Emby** | Webhook ingestion, scrobbles, ratings | Unit-tested & simulated via `simulate_webhook.py --server emby` |
| **AniList** | GraphQL anime scrobble & progress | Unit-tested with mock GraphQL HTTP fixtures |
| **MyAnimeList** | REST v2 anime scrobble & progress | Unit-tested with mock REST HTTP fixtures |
| **Kitsu** | JSON:API v1 anime scrobble & progress | Unit-tested with mock JSON:API fixtures; not live-tested |
| **Letterboxd** | Automated CSV diary export | Unit-tested CSV formatting; awaiting user import verification |
| **Serializd** | TV diary & episode progress sync | Unit-tested with mock REST fixtures; not live-tested |
| **TMDb** | Watchlist & star rating sync | Unit-tested with mock TMDb v3/v4 fixtures; not live-tested |
| **MDBList** | Aggregated critic & user ratings | Unit-tested with mock API fixtures; not live-tested |
| **SeriesGuide / Showly** | Trakt mobile sync relay | Unit-tested Trakt relay logic |

> 💬 **Feedback & Bug Reports**: If you use any Community Beta integrations with live accounts, please share feedback or submit PRs/issues on GitHub. Your logs and real-world results help move platforms into Tier 1!
