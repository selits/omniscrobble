#!/usr/bin/env bash
# Unified local and CI quality gate for Omniscrobble.
# Single source of truth invoked by .github/workflows/ci.yml and scripts/pre-commit-hook.sh.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${REPO_ROOT}"

if [ -x ".venv/bin/python" ]; then
    PYTHON_BIN=".venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
    PYTHON_BIN="python3"
else
    PYTHON_BIN="python"
fi

echo "==> 1/6 Gradual Python lint gate (scripts/check_quality.py)..."
"${PYTHON_BIN}" scripts/check_quality.py

echo "==> 2/6 Python formatting checks (ruff format --check)..."
"${PYTHON_BIN}" -m ruff format --check \
    scripts/check_quality.py tests/test_quality_gate.py \
    scripts/update_openapi_baseline.py scripts/smoke_check.py tests/test_smoke_check.py \
    app/services/settings_manager.py app/services/settings_defaults.py app/services/settings_domains.py app/services/settings_migration.py tests/test_settings_domains.py \
    app/services/notifier.py app/services/notification_preferences.py app/services/notification_delivery.py tests/test_notification_delivery.py \
    app/services/server_reconciliation.py app/services/tracker_reconciliation.py tests/test_reconciliation_stages.py \
    app/media_identity.py tests/test_media_identity.py \
    app/operations.py app/services/operation_conversion.py app/application.py app/lifecycle.py app/services/media_events.py app/routes/ingestion.py app/services/manual_scrobble.py app/routes/manual.py app/services/recovery_diagnostics.py app/routes/recovery.py app/services/dashboard_view.py app/routes/dashboard.py app/routes/activity.py app/routes/queue.py app/routes/settings.py app/routes/automation.py app/routes/webhooks.py app/dependencies.py app/composition.py app/runtime.py app/main.py \
    app/services/log_context.py app/config.py app/resources.py app/clocks.py app/transports.py auth.py tests/conftest.py \
    tests/test_application.py tests/test_lifecycle.py tests/test_media_events.py tests/test_ingestion.py tests/test_manual_workflows.py tests/test_recovery_diagnostics.py tests/test_dashboard_view.py tests/test_http_handler_extraction.py tests/test_operations.py tests/test_test_isolation.py tests/test_composition.py tests/test_runtime_isolation.py tests/test_import_safety.py tests/test_construction_failures.py tests/test_service_clocks.py tests/test_transport_injection.py

"${PYTHON_BIN}" -m ruff format --check \
    app/routes/accounts.py app/routes/incognito.py app/routes/route_binding.py app/routes/stream.py app/routes/system.py app/routes/backups.py app/routes/media.py app/routes/household.py app/routes/analytics.py app/routes/dashboard.py app/services/auth_templates.py app/services/backup_manager.py app/services/event_bus.py app/services/session_polling.py app/services/household_manager.py tests/test_backup_household_analytics_handlers.py tests/test_proactive_alerts_and_auto_backup.py tests/test_core_integrations.py tests/test_cowatch_household.py tests/test_dashboard_auth_manager.py tests/test_route_modules.py tests/test_sse_stream.py tests/test_session_polling.py app/services/incognito_manager.py app/services/incognito_store.py app/services/eligibility.py app/services/operation_conversion.py app/services/manual_scrobble.py tests/helpers.py tests/test_incognito_api.py tests/test_incognito_api_v2.py tests/test_incognito_manager.py tests/test_incognito_store_v2.py tests/test_incognito_schedules_v2.py tests/test_incognito_policy_v2.py tests/test_viewing_eligibility.py tests/test_operations.py tests/test_manual_scrobble.py tests/test_webhook_media.py scripts/build_dashboard_bundle.py tests/test_dashboard_bundle.py app/services/dashboard_renderer.py app/services/dashboard_cards tests/test_dashboard_templates_and_cards.py

echo "==> 3/6 Strict Python type checks (mypy)..."
"${PYTHON_BIN}" -m mypy

echo "==> 4/6 Dashboard source bundle and docs mirror check..."
"${PYTHON_BIN}" scripts/build_dashboard_bundle.py --check

echo "==> 5/6 Dashboard JavaScript lint (npm run lint:js)..."
npm run lint:js

echo "==> 6/6 Markdown documentation lint..."
./scripts/lint_markdown.sh

echo "✓ All CI quality gates passed."
