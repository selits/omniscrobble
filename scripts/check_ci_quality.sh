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
"${PYTHON_BIN}" -m ruff format --check app/ tests/ scripts/ auth.py

echo "==> 3/6 Strict Python type checks (mypy)..."
"${PYTHON_BIN}" -m mypy

echo "==> 4/6 Dashboard source bundle and docs mirror check..."
"${PYTHON_BIN}" scripts/build_dashboard_bundle.py --check

echo "==> 5/6 Dashboard JavaScript lint (npm run lint:js)..."
npm run lint:js

echo "==> 6/6 Markdown documentation lint..."
./scripts/lint_markdown.sh

echo "✓ All CI quality gates passed."
