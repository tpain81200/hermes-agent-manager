#!/usr/bin/env bash
# Runs the tests offline, away from your real Hermes and your real app data.
#   tests/run.sh             unit tests
#   tests/run.sh --browser   also the headless Chrome tests (needs google-chrome or chromium)
set -u
cd "$(dirname "$0")/.."
PY="$PWD/.venv/bin/python"; [ -x "$PY" ] || PY=python3
T="$(mktemp -d "${TMPDIR:-/tmp}/ham-tests.XXXXXX")"; trap 'rm -rf "$T"' EXIT
for v in $(env | sed -nE 's/^((HERMES|HAM|ASK_OWNER)_[A-Z_]*)=.*/\1/p'); do unset "$v"; done
export HAM_DATA_DIR="$T/data" HAM_HERMES_HOME="$T/hermes" HAM_BACKUP_DIR="$T/backups" HAM_TAILSCALE=0 HAM_UPDATE_CHECK=0 PYTHONDONTWRITEBYTECODE=1 TZ=UTC
mkdir -p "$T/hermes"
files=(tests/test_*.py); [ "${1:-}" = "--browser" ] && files+=(tests/*browser_test.py)
bad=0
for f in "${files[@]}"; do
  if "$PY" "$f" > "$T/out" 2>&1; then echo "ok    $f  $(grep -oE '^Ran [0-9]+ tests' "$T/out" | tail -1)$(grep -c '^ok ' "$T/out" | sed 's/^0$//;s/$/ checks/;s/^ checks$//')"
  else echo "FAIL  $f"; cat "$T/out"; bad=1; fi
done
exit $bad
