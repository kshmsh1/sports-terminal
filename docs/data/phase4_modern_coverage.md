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

## Limited online collection

Run `bash scripts/phase4_finish.sh --online` for one bounded batch. The
modern collector shares a persistent budget across invocations against the
same SQLite database. Each attempt reserves a slot before sending, with
at least 15 seconds plus jitter between completed requests and the next
attempt. Limits are eight attempts per rolling half hour and 24 per rolling
day. A failed response stops the batch. Cooldowns begin at 15 minutes and
double on consecutive failures. HTTP 403 and 429 pause for at least a day.
Longer Retry-After values take precedence. These conservative settings
cannot guarantee access. Other standalone scrapers do not share this budget.

Successful and known empty scopes are skipped during normal collection.
Inspect the audit after each batch. An online run can exit nonzero while
coverage is incomplete. No automatic retries or background jobs are needed.
