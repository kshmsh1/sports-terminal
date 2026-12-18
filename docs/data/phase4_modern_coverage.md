# Arcside NBA data through 2025–26

The 2025–26 snapshot covers regular season and playoffs separately. It supplements
an existing v5 site. The older seasons have a smaller set of sources. No data
for 2026–27 is required.

## Run the import and local audit

From the project root run `bash scripts/phase4_finish.sh --offline` for
2025–26. Add `--backfill` to include locally available earlier captures
and optionally `--from-season 2024-25` to set a lower bound. Local recovery
replays compatible defense and shot zone requests and matches existing
NBA.com surface files by scope and parameters. See `phase4-cache.json` in
the coverage directory for reused, empty and rejected inputs. Existing
valid requests take priority. Recovered rows are saved as separate requests.
The previous optional snapshot is still supported.

The wrapper uses the existing NBA virtual environment or creates one and
installs nba_api 1.11.4. It uses the React project's npm dependencies. The
preflight tests both segments, including all 88 Synergy parameter combinations.
The schema scan describes possible mappings in the package. Use the final
report for measurements of real values in the application.

The importer verifies every member against the aggregate checksum in
[the snapshot manifest](phase4_snapshot.json). It resumes compatible captures
and retains previous valid data after an empty or failed refresh. The local
archive is `data/warehouse/nba_api_modern.sqlite`. Publication writes hashed
files and replaces the scope index last under `web/data/nba_static/modern/`.
Allow space for the uncompressed database, the static files and a full backup
of the historical database if adding reviewed games.

The optional `--apply-reviewed-games` checks the ten disputed modern games
against existing local traditional captures. It requires exact teams and
player point totals, valid identities and source reconciliation. Qualified
new rows trigger a SQLite backup before insertion. Pending canonical games
are published using the incremental v5 refresh. Omitting this flag leaves the
canonical database and game index unchanged. If either the database or v5
archive is missing, the report records that verification as unavailable.

Live NBA collection in the finish script requires explicit `--online`. To require a local snapshot and skip NBA HTTP
requests, use

```bash
bash scripts/phase4_finish.sh --offline --snapshot "$HOME/Downloads/Arcside-NBA-through-2025-26.zip" --apply-reviewed-games
```

For later audits of the existing local database, use `bash scripts/phase4_finish.sh --offline`.
The initial Python and npm dependency installation can still need a connection.

## Read the evidence

Open `experimental/arcside-react/evidence/coverage/phase4-gaps.html` in a
browser. The same directory contains Markdown and JSON reports, the React
metric counts and, when available, the v5 warehouse comparison. NBA-only
counts use actual player totals in the React per-game resolver. Local merged
counts require v5 data and unambiguous NBA IDs. The collector tracks each
derived metric's contributing requests in `nba_api_metric_inputs`.

| Snapshot measure | Regular season | Playoffs |
|---|---:|---:|
| Requests returning rows | 266 / 270 | 192 / 196 |
| League lineup responses at 2,000 rows | 24 | 12 |
| Games with Base, Advanced, Misc, Scoring, Usage and shot charts | 1,230 | 85 |
| Players in NBA season totals | 582 | 230 |
| Player metric rows | 79,605 | 28,871 |
| Distinct materialized player metrics | 149 | 149 |
| Numeric catalog fields with at least one finite React result | 171 / 233 | 171 / 233 |
| Directional player and teammate rows | 10,368 | 2,360 |

The full archive contains 666 responses, 620,156 raw rows and 566,545 player
metric rows across 2,860 distinct players. It includes player base and advanced
totals and team advanced data from 1996–97, combine data from 2000–01 and
2024–25 regular season player game logs for verification. One valid player
value makes a metric present. The audit shows the number of players for
every metric, including real zeroes. Conditional metrics can be absent for
players without attempts or eligible events.

## Outstanding source checks

- Player defensive Transition, Cut, OffRebound and Misc yielded empty Synergy
  data in both segments. Team results remain separate.
- The 36 league lineup responses at the row limit may be truncated. Pair
  calculations use the five-player groups and require total minutes within
  0.02 minutes. Houston and Milwaukee fail this check. Brooklyn and Detroit
  pass minutes but fail scoring reconciliation, so scoring rates are withheld.
  All 16 playoff teams pass both checks. Pair rates describe team points and
  differential per 36 minutes on court.
- [Official box-score evidence](phase4_official_boxscore_review.json) covers
  25 disputed games. The 15 older scores disagree with the published player
  sums. These require independent player-level corrections.
- The 62 absent NBA-only metrics include historical advanced statistics,
  impact models, defensive assignments and other player tracking, detailed
  event classifications and roster availability. Check local merged coverage
  before sourcing duplicates. Remaining historical requests depend on which
  teams and feeds existed in each season.
- This report does not certify the owner-local archive or the wider React
  [migration acceptance criteria](../architecture/phase4_react_product_roadmap_2026_11_24.md).

## Resumable online collection

Run from the project root:

```bash
bash scripts/phase4_finish.sh --online --backfill --full-lineups --event-backfill --delay 6
```

The modern and CDN game collectors serialize requests against the same
warehouse using an advisory lock and a durable six-second start-to-start
minimum. Larger requested spacing is supported. There is no half-hour cap,
daily cap, jitter, or automatic cooldown. A network error, HTTP 403/429
or explicit server Retry-After stops further live requests as appropriate;
there are no automatic retries. Respect the server's instructions and terms.
The older standalone historical scrapers are not governed by this shared lock.
Use this wrapper rather than launching simultaneous independent scrapers.

Both segments prioritize base totals, game logs, gravity, leverage, shot
quality, defender tracking, shot locations, shots and lineups. The full-lineup
flag expands capped responses into team partitions while retaining existing
partitions. Verified cached requests and known empty scopes are skipped.
The event flag audits and attempts the missing latest-season public CDN
play-by-play and boxscore pairs using only known canonical game IDs. It
produces a separate Q1 reconciliation report; it does not promote partial
quarters to full-game lineup or possession metrics. Historical PBP remains
in the existing canonical archive and must be independently verified.

At six seconds, 1,000 network attempts take at least about 100 minutes,
and a full historical backfill can take much longer. The pipeline remains
resumable; incomplete audit evidence is reported as a nonzero exit.

## Additional metric recovery and source coverage

- Local replay considers the static capture and raw normalized counterpart
  separately. Invalid captures retain their reasons in `phase4-cache.json`;
  compatibility is never inferred from a matching filename alone.
- Shot charts are reconciled against player season FGM and FGA before deriving
  exact court-zone frequencies, counts, and percentages. The conservative
  heave definition is a recorded attempt of at least 40 feet with 0 or 1
  whole seconds remaining in a period. Missing clocks or distances do not
  become zero. A direct official zone source takes precedence.
- The canonical warehouse is queried read-only for PER, BPM, OBPM, DBPM,
  VORP, WS, OWS and DWS. Only unique NBA identities and exact GP/FGA/PTS totals
  with explicit historical field provenance qualify. Combined totals are
  required for traded players.
- React audit now measures delivery per player and field. It distinguishes
  unresolved values from intentional existing-resolver precedence (for
  example, rate-adjusted personal fouls and rounded NBA percentages).

### Additional providers

Existing authorized local JSON exports may be placed in
`data/warehouse/phase4_provider_metrics/` (or specify `--provider-dir`).
The ingestion records source, version, definition, sample and SHA-256;
provider values only fill missing modern values. Raw exports are not
automatically downloaded, and an export does not establish usage rights.

Supported example schema (synthetic values, not real NBA data):

```json
{
  "provider": "dunks-and-threes",
  "season": "2025-26",
  "segment": "regular",
  "authorized": true,
  "basis": "season_segment",
  "source_url": "https://dunksandthrees.com/",
  "version": "provider-release-id",
  "definition": "Provider's definition and time basis",
  "rows": [{"nba_id": "123", "gp": 50, "metric": "epm", "value": 1.5}]
}
```

Candidate sources and restrictions:

| Data | Source | Integration requirement |
|---|---|---|
| Historical event & shot archive | [shufinskiy/nba_data](https://github.com/shufinskiy/nba_data) | Verify underlying NBA rights and per-game identities, totals and event order |
| Enhanced possessions | [pbpstats](https://pbpstats.readthedocs.io/en/latest/) | Offline parser of local game files; code license is not a data license |
| EPM | [Dunks & Threes](https://dunksandthrees.com/) | Authorized historical season-segment export; preserve provider definition |
| LEBRON | [BBall Index](https://www.bball-index.com/) | Authorized season-segment export |
| DARKO | [DARKO](https://www.darko.app/about) | DPM is a projection, not a season average; only an explicitly matching authorized export qualifies; [terms](https://beta.darko.app/assistant-terms) |
| Injury and eligibility | [NBA official injury reports](https://official.nba.com/) | Time-stamped status/roster/transactions matched to game IDs; no DNP-as-injury inference |
| Measurements | NBA Draft Combine and authorized measurement records | Exact NBA IDs and inches/pounds; missing fields remain null |

The optional provider files support existing exports, not substitutes for
these separately sourced data sets. Missing or unauthorized sources remain
gaps. Review `phase4-providers.json`, `phase4-cache.json`, `phase4-events-*.json`,
`react-metric-counts.json` and `phase4-gaps.md` for the actual local outcome.

### Verification of the extended implementation

The checksummed 666-response archive was replayed in a separate test warehouse
(658 populated, 8 empty). The derived metric pass produced 579,615 records,
150 distinct stored metric keys, 2,860 distinct players and 60 season/segment
scopes, with no materialization warnings. The actual React numeric resolver
found 172/233 numeric fields in both 2025–26 segments, with every linked
published value resolving. The main app build requires the project's npm
dependencies; the isolated resolver test used Node's TypeScript support.

A live gravity request returned 234 player records. Four uncached playoff
lineup partitions (Boston/Denver, three- and four-player Base) returned
610 rows in total. A subsequent public CDN PBP probe returned HTTP 403;
live requests were stopped. These test-warehouse captures are not automatically
transferred into an owner-local warehouse. The owner-local finish runner
reuses the owner's caches and retrieves only missing expected scopes.
