#!/usr/bin/env bash
set -euo pipefail
exec bash "$(dirname "$0")/nba_api_python.sh" "tools/audit_nba_api_metric_coverage.py" "$@"
