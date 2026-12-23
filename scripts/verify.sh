#!/usr/bin/env bash
# Local gate mirroring CI. Run before pushing (installed as a git pre-push hook by
# scripts/install-hooks.sh).
#
#   scripts/verify.sh           backend + frontend checks
#   scripts/verify.sh --build   also run the production frontend build
#
# Bypass in an emergency: SKIP_VERIFY=1 git push   (or git push --no-verify)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BUILD=0
[[ "${1:-}" == "--build" ]] && BUILD=1

step() { printf '\n\033[1;32m==> %s\033[0m\n' "$*"; }

cd "$ROOT/backend"
PY=".venv/bin/python"
[[ -x "$PY" ]] || { echo "backend/.venv missing: create it and install requirements first" >&2; exit 1; }

# ruff runs inside scripts/quality.py (ratcheted: no new finding allowed)
step "mypy"
.venv/bin/mypy src
step "pytest (unit + end-to-end pipeline, coverage gate)"
PYTHONPATH=. "$PY" -m pytest -q --cov --cov-report=term:skip-covered

cd "$ROOT/frontend"
[[ -d node_modules ]] || { step "npm ci"; npm ci; }
step "svelte-check"
npm run --silent check
step "frontend tests"
npm run --silent test
step "i18n completeness"
npm run --silent i18n:check
if [[ $BUILD -eq 1 ]]; then
  step "frontend build"
  npm run --silent build
fi

step "quality gate (ratcheted baseline; tests already ran above)"
python3 "$ROOT/scripts/quality.py" --fast

printf '\n\033[1;32mAll checks passed.\033[0m\n'
