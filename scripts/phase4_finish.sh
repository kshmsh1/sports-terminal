#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ ! -x experimental/arcside-react/node_modules/.bin/vite ]]; then
  (cd experimental/arcside-react && npm ci --no-audit --no-fund)
fi
bash scripts/nba_api_python.sh -m unittest discover -s test -p 'phase4_*test.py'
bash scripts/audit_nba_api_metric_coverage.sh --check
exec bash scripts/nba_api_python.sh tools/phase4_finish.py "$@"
