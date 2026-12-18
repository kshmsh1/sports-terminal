#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
VENV="${SPORTS_TERMINAL_NBA_API_VENV:-$ROOT/.nba-api-venv}"
PYTHON="$VENV/bin/python"
if [[ ! -x "$PYTHON" ]]; then
  python3 -m venv "$VENV"
fi
if ! "$PYTHON" -c 'from importlib.metadata import version; assert version("nba_api")=="1.11.4"; import nba_api.stats.endpoints, requests' 2>/dev/null; then
  "$PYTHON" -m pip install --quiet 'nba_api==1.11.4'
fi
exec "$PYTHON" "$@"
