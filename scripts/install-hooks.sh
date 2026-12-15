#!/usr/bin/env bash
# Installs a git pre-push hook that runs scripts/verify.sh.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HOOK="$(git -C "$ROOT" rev-parse --git-path hooks)/pre-push"
mkdir -p "$(dirname "$HOOK")"

cat > "$HOOK" <<'EOF'
#!/usr/bin/env bash
# Installed by scripts/install-hooks.sh
if [[ "${SKIP_VERIFY:-0}" == "1" ]]; then
  echo "pre-push: SKIP_VERIFY=1, skipping checks"
  exit 0
fi
exec "$(git rev-parse --show-toplevel)/scripts/verify.sh"
EOF
chmod +x "$HOOK"
echo "Installed pre-push hook: $HOOK"
