"""Build additive, content-addressed NBA Stats shards without modifying v5 sources."""
import collections
import hashlib
import itertools
import json
import os
from pathlib import Path
import tempfile

try:
    from tools.phase4_modern_metrics import values, number
    from tools.phase4_provider_metrics import augment
except ModuleNotFoundError:
    from phase4_modern_metrics import values, number
    from phase4_provider_metrics import augment


def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(data)
    os.replace(f.name, path)


def encoded(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")).encode()


def fact_rows(db, scope, where, args=()):
    return db.execute("SELECT * FROM nba_api_facts WHERE season=? AND season_type=? AND " + where,
                      (*scope, *args))


def make_pairs(groups, totals):
    """Use disjoint five-player units only. Reconcile minutes and both scores per team."""
    pairs, audit = [], {}
    for tid, base in totals.items():
        lineups = groups.get(tid, {})
        if not lineups:
            audit[tid] = "missing five-player lineups"
            continue
        if any(len(set(m)) != 5 or len(m) != 5 for m in lineups):
            audit[tid] = "invalid five-player lineup"
            continue
        sides = list(lineups.values())
        def agrees(field, tolerance):
            vals = [number(r.get(field)) for r in sides]
            expected = number(base.get(field))
            return expected is not None and None not in vals and abs(sum(vals) - expected) <= tolerance
        if (not agrees("MIN", 0.02) or any(x["MIN"] < 0 for x in sides)
                or len({x["TEAM_ABBREVIATION"] for x in sides}) != 1):
            audit[tid] = "incomplete team minutes or identity"
            continue
        score_ok = agrees("PTS", 0) and agrees("PLUS_MINUS", 0)
        audit[tid] = "verified" if score_ok else "minutes only, scoring mismatch"
        totals_a, joint = collections.defaultdict(collections.Counter), collections.defaultdict(collections.Counter)
        fields = ("MIN", "PTS", "PLUS_MINUS") if score_ok else ("MIN",)
        for members, stats in lineups.items():
            part = {k: stats[k] for k in fields}
            for a in members:
                totals_a[a].update(part)
            for key in itertools.combinations(sorted(members), 2):
                joint[key].update(part)

        def rates(c):
            if not score_ok or c["MIN"] < 0.0001:
                return {}
            return {"pts": 36 * c["PTS"] / c["MIN"], "plus_minus": 36 * c["PLUS_MINUS"] / c["MIN"]}

        for (a, b), together in sorted(joint.items()):
            if together["MIN"] <= 0:
                continue
            for player, other in ((a, b), (b, a)):
                # Counter subtraction drops negative plus/minus. Preserve it.
                alone = {k: totals_a[player][k] - together[k] for k in fields}
                pairs.append({"team": sides[0]["TEAM_ABBREVIATION"], "player_id": player,
                              "teammate_id": other, "minutes_with": round(together["MIN"], 4),
                              "minutes_without": round(max(0, alone["MIN"]), 4),
                              "with": rates(together), "without": rates(alone)})
    return pairs, audit


def identity_map(history):
    """Exact, one-to-one warehouse identity mapping; never match by player name."""
    import sqlite3
    from contextlib import closing
    if history is None or not Path(history).is_file():
        return {}
    try:
        from tools.phase4_materialize_with_without import player_identity_catalog
    except ModuleNotFoundError:
        from phase4_materialize_with_without import player_identity_catalog
    with closing(sqlite3.connect(Path(history).resolve().as_uri()+"?mode=ro", uri=True)) as db:
        by_nba = player_identity_catalog(db)
    reverse = collections.defaultdict(set)
    for nba, canonical in by_nba.items():
        reverse[canonical].add(nba)
    return {key: next(iter(ids)) for key, ids in reverse.items() if len(ids)==1}


def publish(db, root, scope, identities=None):
    season, segment = scope
    dest = Path(root) / "modern" / season / segment
    sources = {}
    for r in db.execute("""SELECT q.*, a.request_id AS chosen FROM nba_api_active a
                           JOIN nba_api_requests q USING(request_id) WHERE a.season=? AND a.season_type=?
                           ORDER BY a.endpoint_key, a.variant_key""", scope):
        sources[r["request_id"]] = dict(endpoint=r["endpoint_key"], variant=r["variant_key"],
                                        rows=r["row_count"], sha256=r["response_sha256"],
                                        captured=r["started_at"], parameters=json.loads(r["kwargs_json"]))
    if not sources:
        return {"published": False, "reason": "no active responses"}
    previous = dest / "index.json"
    if previous.is_file():
        old = json.loads(previous.read_bytes())
        old_keys = {(r["endpoint"], r["variant"]) for r in old["sources"].values()}
        missing = old_keys - {(r["endpoint"], r["variant"]) for r in sources.values()}
        if missing:
            raise ValueError(f"Refusing to drop {len(missing)} published sources for {scope}")
    def save(value):
        data = encoded(value)
        name = hashlib.sha256(data).hexdigest() + ".json"
        path = dest / name
        if not path.exists() or path.read_bytes() != data:
            atomic(path, data)
        return name

    bases, team_bases, teams, groups = {}, {}, {}, collections.defaultdict(dict)
    for r in fact_rows(db, scope, "variant_key='base' AND endpoint_key IN ('league_player_stats','league_team_stats')"):
        d = json.loads(r["payload_json"])
        if r["grain"] == "player_season":
            bases[r["player_id"]] = d
        else:
            team_bases[r["team_id"]] = d

    base_fields = {"games":"GP", "minutes":"MIN", "points":"PTS", "assists":"AST", "rebounds":"REB",
                   "offensive_rebounds":"OREB", "defensive_rebounds":"DREB", "steals":"STL", "blocks":"BLK",
                   "turnovers":"TOV", "personal_fouls":"PF", "plus_minus":"PLUS_MINUS", "field_goals_made":"FGM",
                   "field_goal_attempts":"FGA", "three_pointers_made":"FG3M", "three_point_attempts":"FG3A",
                   "free_throws_made":"FTM", "free_throw_attempts":"FTA"}
    base_rows = {pid: {k: d.get(v) for k, v in base_fields.items()} for pid, d in bases.items()}
    bios = {}
    for row in fact_rows(db, scope, "endpoint_key='player_bio_stats'"):
        d = json.loads(row["payload_json"])
        bios[row["player_id"]] = {"bio_college": d.get("COLLEGE"), "bio_country": d.get("COUNTRY")}
    players, stints = {}, collections.defaultdict(dict)
    selected_sources = collections.defaultdict(collections.Counter)
    # Matching by final team alone would incorrectly promote a traded player's stint.
    for r in db.execute("""SELECT * FROM nba_api_metric_values WHERE season=? AND season_type=?
                           ORDER BY CASE source_endpoint WHEN 'LeagueDashPlayerStats' THEN 0
                                   WHEN 'PlayerEstimatedMetrics' THEN 2 WHEN 'ShotChartDetail' THEN 3 ELSE 1 END,
                                   recipe_priority, metric_key, source_endpoint, source_dataset, variant_key, request_id""", scope):
        pid, tid = r["player_id"], r["team_id"]
        if r["source_endpoint"] in ("SynergyPlayTypes", "TeamPlayerOnOffSummary"):
            stints[pid].setdefault(tid, {})[r["metric_key"]] = r["metric_value"]
            base = bases.get(pid, {})
            if base.get("TEAM_COUNT") != 1 or str(base.get("TEAM_ID")) != tid:
                continue
        metrics = players.setdefault(pid, {})
        if r["metric_key"] not in metrics:
            metrics[r["metric_key"]] = r["metric_value"]
            selected_sources[r["metric_key"]][r["source_endpoint"]+"/"+r["variant_key"]] += 1

    provider_sources = augment(db, scope, bases, players)

    for r in fact_rows(db, scope, "grain='team_season'"):
        tid = r["team_id"]
        team = teams.setdefault(tid, {"metrics": {}})
        if r["team_abbreviation"]:
            team["abbr"] = r["team_abbreviation"]
        d = json.loads(r["payload_json"])
        team["metrics"].update(values(r["endpoint_key"], r["variant_key"], d, team_bases.get(tid, {})))
    partitioned = collections.defaultdict(dict)
    for r in fact_rows(db, scope, "grain='lineup' AND (variant_key='5_base' OR variant_key LIKE '5_base_%') ORDER BY variant_key"):
        members = tuple(r["members"].split("-"))
        tid = r["team_id"]
        # Prefer the complete team request, never append a league subset to it.
        bucket = groups[tid] if r["variant_key"] == "5_base" else partitioned[tid]
        bucket[members] = json.loads(r["payload_json"])
    # Evaluate both independent samples. A truncated team partition must not
    # displace a complete league response (or vice versa).
    pairs, lineup_audit, lineup_sources = [], {}, {}
    for tid, base in team_bases.items():
        candidates = []
        for label, sample in (("team", partitioned), ("league", groups)):
            records, checks = make_pairs(sample, {tid: base})
            candidates.append((records, checks[tid], label))
        lineup_sources[tid] = {label: verdict for _,verdict,label in candidates}
        records, verdict, label = max(candidates, key=lambda x: (
            x[1]=="verified", bool(x[0]), x[2]=="team"))
        pairs.extend(records)
        lineup_audit[tid] = verdict
    split_path = save({"season": season, "segment": segment, "rows": pairs, "teams": lineup_audit, "candidate_checks": lineup_sources}) if pairs else None

    tables = []
    for rid, source in sources.items():
        if source["endpoint"] in ("shot_chart", "player_game_logs", "handle_score", "dunk_tracking"):
            continue
        for dataset, in db.execute("SELECT dataset FROM nba_api_result_sets WHERE request_id=?", (rid,)):
            rows = [json.loads(r[0]) for r in db.execute(
                "SELECT payload_json FROM nba_api_raw_rows WHERE request_id=? AND dataset=? ORDER BY row_number",
                (rid, dataset))]
            if rows:
                tables.append(dict(request=rid, dataset=dataset, path=save(rows), count=len(rows)))

    game_paths = {}
    rows = fact_rows(db, scope, """game_id<>'' ORDER BY game_id,endpoint_key,variant_key,entity_id""")
    for gid, records in itertools.groupby(rows, lambda r: r["game_id"]):
        tables_game = collections.defaultdict(list)
        for row in records:
            key = row["variant_key"] if row["grain"] == "player_game" else row["endpoint_key"]
            tables_game[key].append(json.loads(row["payload_json"]))
        game_paths[gid] = save({"season": season, "segment": segment, "game": gid, "tables": tables_game})

    # Only the index changes in place. A failed run cannot point at half-written data.
    index = dict(contract="arcside-modern-v1", season=season, segment=segment, sources=sources,
                 players=players, identity_map=identities or {}, metric_source_counts=selected_sources, provider_sources=provider_sources, bios=bios, bases=base_rows, stints=stints, teams=teams, tables=tables, games=game_paths, pairs=split_path, lineup_checks=lineup_audit, lineup_candidates=lineup_sources)
    atomic(previous, encoded(index))
    return {"published": True, "players": len(players), "teams": len(teams), "games": len(game_paths),
            "tables": len(tables), "pairs": len(pairs), "lineups": lineup_audit,
            "season_metrics": dict(collections.Counter(k for row in players.values() for k in row))}
