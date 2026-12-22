#!/usr/bin/env bash
# Fast pre-commit hook: Run unified quality gates, Gitleaks, and optional non-Playwright unit tests.
# Install: cp scripts/pre-commit-hook.sh .git/hooks/pre-commit && chmod +x .git/hooks/pre-commit
# Skip unit tests during quick iteration with: FAST_COMMIT=1 git commit ...

set -euo pipefail

echo "==> Running fast pre-commit quality gate..."

# 1. Unified CI quality gate (ruff, mypy, bundle/docs mirror, JS lint, markdownlint)
./scripts/check_ci_quality.sh

# 2. Gitleaks secret scan
echo "==> Running Gitleaks secret detection..."
if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
    docker run --rm -v "$(pwd):/path" zricethezav/gitleaks:latest detect --source="/path"
elif command -v gitleaks >/dev/null 2>&1; then
    gitleaks detect
else
    echo "⚠ Warning: Neither docker nor gitleaks CLI found; skipping secret scan."
fi

# 3. Fast non-Playwright unit tests (skip with FAST_COMMIT=1)
if [ "${FAST_COMMIT:-0}" = "1" ]; then
    echo "==> Skipping unit tests (FAST_COMMIT=1)."
else
    echo "==> Running fast unit tests (excluding Playwright)..."
    if [ -x ".venv/bin/pytest" ]; then
        .venv/bin/pytest -q -n auto --ignore=tests/test_dashboard_playwright.py
    elif command -v pytest >/dev/null 2>&1; then
        pytest -q -n auto --ignore=tests/test_dashboard_playwright.py
    else
        echo "⚠ Error: pytest not found."
        exit 1
    fi
fi

echo "✓ Pre-commit checks passed."
