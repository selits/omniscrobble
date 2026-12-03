# CQ-017 — Dashboard Orchestration and Typed View Data

**Status: In review; implementation complete on `chore/code-quality-baseline`.**
These measurements retain the CQ-017 snapshot. Subsequent CQ-018 work is recorded
in [HTTP handler extraction](HTTP_HANDLER_EXTRACTION.md).
No commit, push, release or GitHub matrix execution is claimed. Incognito has not
started; Gate C remains closed pending the separate review after CQ5.

## Component boundaries

`app/services/dashboard_view.py` gathers per-application services into
`DashboardViewData`, with explicit typed scope, statistics, activity and card
values. It preserves the existing template replacement contract and imports no
HTTP framework or production controller. Raw upstream responses stay inside the
builder; its returned values describe presentation. The existing
`DashboardRenderer` retains card markup and template substitution.

`app/routes/dashboard.py` resolves viewer identity and HTTP scope, invokes the
builder and applies HTML response headers and cookies. `ProductionRuntime` retains
its existing route declarations and compatibility delegates. Each invocation
binds current owned services, tracker references and callbacks without creating
clients, stores or tasks. The extraction introduces no alternate registry or
policy engine. Card/template splitting and escaping-engine evaluation remain
later frontend tasks.

## Preserved contracts and cookie correction

Public views retain masked account/partner names and webhook hosts, ports and
secrets. Admin views retain real setup information and controls. Member activity,
playback, analytics and totals stay profile-scoped; global administrative cards
are omitted. Demo identity and core presentation data remain synthetic regardless
of a caller's member identity. Connection, pause and token-health presentation,
manual tracker selections, external webhook URL precedence, forwarded HTTPS,
future-schema queue bypass and existing error propagation remain unchanged.

The old dashboard set `admin_token` on the injected response, then replaced it
with an `HTMLResponse`. The browser never received that cookie. Query-token login
now sets the cookie on the response actually returned, preserving its intended
HttpOnly, 30-day, `SameSite=lax` and HTTPS-secure attributes. CSRF cookie creation,
configured SameSite policy and existing-cookie behavior are retained. Full-app
regressions verify persistent access and rejection of cookie-authenticated writes
without the matching CSRF header. Invalid tokens and demo requests do not create
an admin cookie; open mode creates no authentication cookies. No authorization
rule or CSRF exemption was introduced.

## Verification

Machine-readable results and tested source hashes are recorded in
`docs/baselines/cq3-dashboard-2026-12-01/verification.json`.

| Check | Result |
| --- | --- |
| Python 3.12.3 complete suite, seed `20261130` | **754 passed, 2 intentional skips**, 229.77 seconds; Chromium, Firefox and WebKit; external networking disabled |
| Python 3.14.10 non-browser suite, seed `0` | **663 passed**, 32.46 seconds, outside sandbox; source state metadata unchanged |
| New independent and full-app dashboard contracts | **31 passed** as part of both final complete applicable collections |
| Original-method presentation comparison | **12 passed**; all template replacements match across four viewer scopes and three connection states; old/new cookie observations confirm the correction |
| Assertions | All **3,804** previous assertions and test files unchanged; **54** new assertions |
| Coverage | **79.52% overall / 91.95% normalizer**; unchanged 76% / 90% floors |
| Dashboard component coverage | **98.22%** view builder; **100.00%** HTTP handler |
| Scoped quality | Strict mypy: **19 files**; formatting: **37 files**; Ruff: **782 legacy / 0 new** |
| Documentation/build/security | Markdown, actionlint, shell syntax and bundle pass; source-snapshot and 138-commit history Gitleaks scans find zero leaks |

The final two skips delegate mobile emulation to Chromium; Firefox and WebKit
execute their other cases. The existing Starlette TestClient/httpx deprecation
warning remains. An initial container installed newly resolved Playwright 1.65.2
against the 1.63.0 browser image and returned 663 passed / 93 skips. That run was
not accepted as browser verification. Installing the workspace's matching
constraints produced the final complete result above. An initial focused
full-app test stalled inside the filesystem sandbox; outside-sandbox runs passed.

Default and two independent production apps retain the complete CQ0 OpenAPI
schema: 163 method/path operations, 140 paths and 43 schemas. API descriptions,
architecture/module manifests and scoped quality commands are synchronized.
No environment variable, runtime dependency, persisted format or SQL pragma was
introduced. Configuration manuals and `.env.example` need no changes. The static
demo was regenerated in the isolated snapshot and synchronized to
`docs/index.html`; dashboard CSS and JavaScript remain current.

GitHub matrix execution remains pending; Python 3.10, 3.11 and 3.13 have not run
locally. Earlier individual-process and two-shuffle evidence remains historical.
CQ-017 does not complete CQ3, later frontend modernization or Incognito readiness.
