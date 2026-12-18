# Phase 4 reconciliation pass — through 2025-26

Run on the existing Mac checkout (no external archive required):

```bash
cd ~/sports_terminal
git pull --ff-only
bash scripts/phase4_finish.sh --offline --backfill --historical-events
(cd experimental/arcside-react && npm run build && npm test && npm run test:browser)
```

To resume NBA requests in the latest completed season, with six seconds minimum
start spacing and no arbitrary rolling or daily quota:

```bash
bash scripts/phase4_finish.sh --online --backfill --latest-only --full-lineups --historical-events --event-backfill --delay 6
```

The online invocation stops on a transport failure or server rate-limit response.
It honors Retry-After, does not automatically retry a blocked server, and proceeds
with local publication/auditing. Successful or explicitly empty cached scopes
are not requested again. Historical live collection is a separate opt-in: omit
`--latest-only` when ready. The collector does not fetch 2026-27.

## Evidence and interpretation

* `phase4-cache.json`: granular rejection details, including differing fields on
  conflicting fact keys and expected versus actual parameter values. Exact
  duplicate observations are indexed once; raw payloads are retained.
* `phase4-gaps.json`: actual source counts, verified publication hashes, per-team
  lineup candidate checks, and per-metric definition/format/basis/recipe
  contracts. Recipes requiring definition review remain marked as such.
* `react-metric-counts.json`: identity-link coverage, selected competing source,
  conflict examples and metric-level counts. Do not treat alternative-source
  differences as errors without checking sample and units. Canonical aliases
  take precedence over supported engine calculations, then the supplement and
  explicit derived fallbacks. Within the NBA supplement, the league player
  dashboard precedes other native endpoints, estimated metrics and shot-chart
  derivations; ties have a stable source/variant order. No unrelated provider
  value is substituted for a proprietary metric.
* `phase4-historical-pairs.json`: observed PBP minutes and accepted periods,
  not inferred full-season player statistics. `phase4-providers.json` also
  records whether local PBP-assisted scoring passed exact game-log and season
  reconciliation. No unresolved event categories are turned into zeroes.

The existing 666-response snapshot was replayed locally for engineering
validation, yielding 658 populated and eight empty responses, 579,615
materialized metric rows over 60 scopes, and 150 materialized keys. The resolver
covered 172 of 233 numeric catalog metrics in both 2025-26 segments; 582 regular
season players and 230 playoff players were assessed. This snapshot is not the
user's full Mac warehouse. Actual local rejection recovery, frontend parity,
remaining request inventory, and event certification must be measured against
that warehouse; do not mark the comprehensive coverage gate complete based
on this isolated replay.
