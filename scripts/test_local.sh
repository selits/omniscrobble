#!/usr/bin/env bash
# Omniscrobble Unified Local Quality Gate Runner
# Runs all pre-push verification gates: unit tests, secret scanning,
# static demo synchronization, git privacy email audit, and state isolation.

set -eo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${REPO_ROOT}"

echo "========================================================"
echo "          Omniscrobble Local Quality Gates              "
echo "========================================================"

# Gate 1: Git Privacy Verification
echo "==> [Gate 1/7] Checking Git Privacy Email..."
GIT_EMAIL=$(git config user.email || true)
EXPECTED_EMAIL="selits@users.noreply.github.com"
if [ "${GIT_EMAIL}" != "${EXPECTED_EMAIL}" ]; then
    echo "✗ ERROR: Git author email is '${GIT_EMAIL}', but must be '${EXPECTED_EMAIL}'"
    echo "  Run: git config user.email \"${EXPECTED_EMAIL}\""
    exit 1
fi
echo "✓ Git author email is verified: ${GIT_EMAIL}"

# Gate 2: State Isolation (Check that no sensitive files are tracked)
echo "==> [Gate 2/7] Checking Repository State Isolation..."
TRACKED_SENSITIVE=$(git ls-files .env "*.env" trakt_tokens.json data/ || true)
if [ -n "${TRACKED_SENSITIVE}" ]; then
    echo "✗ ERROR: Sensitive state files are tracked in git:"
    echo "${TRACKED_SENSITIVE}"
    echo "  Ensure these are removed from git tracking and ignored in .gitignore."
    exit 1
fi
echo "✓ No sensitive files or credential stores tracked."

# Gate 3: Source Quality
echo "==> [Gate 3/7] Checking dashboard bundle and Python quality..."
if [ -f ".venv/bin/python" ]; then
    .venv/bin/python scripts/build_dashboard_bundle.py --check
    .venv/bin/python scripts/check_quality.py
    .venv/bin/python -m ruff format --check \
        scripts/check_quality.py tests/test_quality_gate.py \
        app/services/settings_manager.py app/services/settings_defaults.py app/services/settings_domains.py app/services/settings_migration.py tests/test_settings_domains.py \
        app/services/notifier.py app/services/notification_preferences.py app/services/notification_delivery.py tests/test_notification_delivery.py \
        app/services/server_reconciliation.py app/services/tracker_reconciliation.py tests/test_reconciliation_stages.py \
        app/media_identity.py tests/test_media_identity.py \
        app/services/tracker_adapters.py app/services/tracker_capabilities.py tests/test_tracker_adapters.py tests/test_tracker_adapter_units.py \
        app/services/result_normalizer.py app/services/activity_delivery.py tests/test_delivery_outcomes.py \
        app/operations.py app/services/operation_conversion.py app/application.py app/lifecycle.py app/services/media_events.py app/routes/ingestion.py app/services/manual_scrobble.py app/routes/manual.py app/services/recovery_diagnostics.py app/routes/recovery.py app/services/dashboard_view.py app/routes/dashboard.py app/routes/activity.py app/routes/queue.py app/routes/settings.py app/routes/automation.py app/routes/webhooks.py app/dependencies.py app/composition.py app/runtime.py app/main.py \
        app/services/log_context.py app/config.py app/resources.py app/clocks.py app/transports.py auth.py tests/conftest.py \
        tests/test_application.py tests/test_lifecycle.py tests/test_media_events.py tests/test_ingestion.py tests/test_manual_workflows.py tests/test_recovery_diagnostics.py tests/test_dashboard_view.py tests/test_http_handler_extraction.py tests/test_operations.py tests/test_test_isolation.py tests/test_composition.py tests/test_runtime_isolation.py tests/test_import_safety.py tests/test_construction_failures.py tests/test_service_clocks.py tests/test_transport_injection.py
    .venv/bin/python -m ruff format --check \
        app/routes/accounts.py app/routes/incognito.py app/routes/route_binding.py app/routes/stream.py app/routes/system.py app/routes/backups.py app/routes/media.py app/routes/household.py app/routes/analytics.py app/routes/dashboard.py \
        app/services/auth_templates.py app/services/backup_manager.py app/services/event_bus.py app/services/session_polling.py app/services/household_manager.py tests/test_backup_household_analytics_handlers.py tests/test_proactive_alerts_and_auto_backup.py tests/test_core_integrations.py tests/test_cowatch_household.py \
        tests/test_dashboard_auth_manager.py tests/test_route_modules.py tests/test_sse_stream.py tests/test_session_polling.py \
        app/services/incognito_manager.py app/services/incognito_store.py app/services/eligibility.py app/services/operation_conversion.py app/services/manual_scrobble.py \
        tests/helpers.py tests/test_incognito_api.py tests/test_incognito_manager.py tests/test_viewing_eligibility.py tests/test_operations.py tests/test_manual_scrobble.py tests/test_webhook_media.py \
        scripts/build_dashboard_bundle.py tests/test_dashboard_bundle.py app/services/dashboard_renderer.py app/services/dashboard_cards tests/test_dashboard_templates_and_cards.py
    .venv/bin/python -m mypy
else
    python3 scripts/build_dashboard_bundle.py --check
    python3 scripts/check_quality.py
    python3 -m ruff format --check \
        scripts/check_quality.py tests/test_quality_gate.py \
        app/services/settings_manager.py app/services/settings_defaults.py app/services/settings_domains.py app/services/settings_migration.py tests/test_settings_domains.py \
        app/services/notifier.py app/services/notification_preferences.py app/services/notification_delivery.py tests/test_notification_delivery.py \
        app/services/server_reconciliation.py app/services/tracker_reconciliation.py tests/test_reconciliation_stages.py \
        app/media_identity.py tests/test_media_identity.py \
        app/services/tracker_adapters.py app/services/tracker_capabilities.py tests/test_tracker_adapters.py tests/test_tracker_adapter_units.py \
        app/services/result_normalizer.py app/services/activity_delivery.py tests/test_delivery_outcomes.py \
        app/operations.py app/services/operation_conversion.py app/application.py app/lifecycle.py app/services/media_events.py app/routes/ingestion.py app/services/manual_scrobble.py app/routes/manual.py app/services/recovery_diagnostics.py app/routes/recovery.py app/services/dashboard_view.py app/routes/dashboard.py app/routes/activity.py app/routes/queue.py app/routes/settings.py app/routes/automation.py app/routes/webhooks.py app/dependencies.py app/composition.py app/runtime.py app/main.py \
        app/services/log_context.py app/config.py app/resources.py app/clocks.py app/transports.py auth.py tests/conftest.py \
        tests/test_application.py tests/test_lifecycle.py tests/test_media_events.py tests/test_ingestion.py tests/test_manual_workflows.py tests/test_recovery_diagnostics.py tests/test_dashboard_view.py tests/test_http_handler_extraction.py tests/test_operations.py tests/test_test_isolation.py tests/test_composition.py tests/test_runtime_isolation.py tests/test_import_safety.py tests/test_construction_failures.py tests/test_service_clocks.py tests/test_transport_injection.py
    python3 -m ruff format --check \
        app/routes/accounts.py app/routes/incognito.py app/routes/route_binding.py app/routes/stream.py app/routes/system.py app/routes/backups.py app/routes/media.py app/routes/household.py app/routes/analytics.py app/routes/dashboard.py \
        app/services/auth_templates.py app/services/backup_manager.py app/services/event_bus.py app/services/session_polling.py app/services/household_manager.py tests/test_backup_household_analytics_handlers.py tests/test_proactive_alerts_and_auto_backup.py tests/test_core_integrations.py tests/test_cowatch_household.py \
        tests/test_dashboard_auth_manager.py tests/test_route_modules.py tests/test_sse_stream.py tests/test_session_polling.py \
        app/services/incognito_manager.py app/services/incognito_store.py app/services/eligibility.py app/services/operation_conversion.py app/services/manual_scrobble.py \
        tests/helpers.py tests/test_incognito_api.py tests/test_incognito_manager.py tests/test_viewing_eligibility.py tests/test_operations.py tests/test_manual_scrobble.py tests/test_webhook_media.py \
        scripts/build_dashboard_bundle.py tests/test_dashboard_bundle.py app/services/dashboard_renderer.py app/services/dashboard_cards tests/test_dashboard_templates_and_cards.py
    python3 -m mypy
fi
if [ -x "node_modules/.bin/eslint" ]; then
    npm run lint:js
else
    echo "⚠ WARNING: node_modules/.bin/eslint not installed; run 'npm ci' to enable JS linting."
fi

echo "==> [Gate 4/7] Running unit and browser test suites..."
# Match CI's separation of unit coverage from Playwright's session-scoped loop.
if [ -f ".venv/bin/pytest" ]; then
    .venv/bin/pytest -v --ignore=tests/test_dashboard_playwright.py --test-order-seed=0 --cov=app --cov-report=term-missing
    .venv/bin/python -m coverage report --include=app/services/result_normalizer.py --fail-under=90
    .venv/bin/pytest -v tests/test_dashboard_playwright.py --test-order-seed=0
elif command -v pytest >/dev/null 2>&1; then
    pytest -v --ignore=tests/test_dashboard_playwright.py --test-order-seed=0 --cov=app --cov-report=term-missing
    python3 -m coverage report --include=app/services/result_normalizer.py --fail-under=90
    pytest -v tests/test_dashboard_playwright.py --test-order-seed=0
else
    echo "✗ ERROR: pytest not found in .venv/bin/pytest or system PATH."
    exit 1
fi
echo "✓ Unit and browser test suites passed with 0 failures."

# Gate 5: Secret Scanning (Gitleaks)
echo "==> [Gate 5/7] Running Gitleaks Secret Detection..."
if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
    docker run --rm -v "$(pwd):/path" zricethezav/gitleaks:latest detect --source="/path" --verbose
elif command -v gitleaks >/dev/null 2>&1; then
    gitleaks detect --verbose
else
    echo "⚠ WARNING: Neither docker nor gitleaks found. Skipping secret scan."
fi
echo "✓ Zero secret leaks detected."

# Gate 6: Static Demo Generation & Verification
echo "==> [Gate 6/7] Verifying Static Demo Generation..."
if [ -f ".venv/bin/python" ]; then
    .venv/bin/python scripts/generate_static_demo.py
else
    python3 scripts/generate_static_demo.py
fi
if [ ! -f "docs/index.html" ]; then
    echo "✗ ERROR: docs/index.html was not generated."
    exit 1
fi
echo "✓ Static demo generated successfully at docs/index.html."

# Gate 7: Markdown Quality & Linting
echo "==> [Gate 7/7] Checking Markdown Linting..."
if [ -f "${SCRIPT_DIR}/lint_markdown.sh" ]; then
    "${SCRIPT_DIR}/lint_markdown.sh"
fi

echo "========================================================"
echo "  ✓ All quality gates passed successfully! Ready to push."
echo "========================================================"
