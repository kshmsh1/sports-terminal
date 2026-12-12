#!/usr/bin/env bash
set -euo pipefail
exec bash "$(dirname "$0")/nba_api_python.sh" "tools/collect_nba_api_modern_stats.py" "$@"
