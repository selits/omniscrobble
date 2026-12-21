#!/usr/bin/env bash
# Pre-push hook: Run the full pytest suite (including Playwright where installed) and Gitleaks.
# Install: cp scripts/pre-push-hook.sh .git/hooks/pre-push && chmod +x .git/hooks/pre-push

set -euo pipefail

echo "==> Running pre-push full verification gate..."

# 1. Full test suite (unit + integration + Playwright browsers installed on host)
echo "==> Running full pytest suite..."
if [ -x ".venv/bin/pytest" ]; then
    .venv/bin/pytest -q
elif command -v pytest >/dev/null 2>&1; then
    pytest -q
else
    echo "⚠ Error: pytest not found."
    exit 1
fi

# 2. Gitleaks secret scan
echo "==> Running Gitleaks secret detection..."
if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
    docker run --rm -v "$(pwd):/path" zricethezav/gitleaks:latest detect --source="/path"
elif command -v gitleaks >/dev/null 2>&1; then
    gitleaks detect
else
    echo "⚠ Warning: Neither docker nor gitleaks CLI found; skipping secret scan."
fi

echo "✓ Pre-push verification passed."
