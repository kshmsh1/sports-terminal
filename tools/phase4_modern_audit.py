"""Independent checks for the full NBA plan, stored facts, and published shards."""
import collections
import hashlib
import json
from pathlib import Path
import subprocess

try:
    from tools import collect_nba_api_modern_stats as c
    from tools.phase4_publish_modern import atomic
except ModuleNotFoundError:
    import collect_nba_api_modern_stats as c
    from phase4_publish_modern import atomic


def verified_index(path, season, segment):
    if not path.is_file():
        return None
    index = json.loads(path.read_bytes())
    if (index["contract"], index["season"], index["segment"]) != ("arcside-modern-v1", season, segment):
        raise ValueError(f"Incorrect scope {path}")
    def read(name):
        if len(name) != 69 or not name.endswith(".json") or any(ch not in '0123456789abcdef' for ch in name[:-5]):
            raise ValueError("Invalid publication path")
        data = (path.parent / name).read_bytes()
        if hashlib.sha256(data).hexdigest() != name[:-5]:
            raise ValueError("Shard hash mismatch " + name)
        return json.loads(data)
    for table in index["tables"]:
        if table["request"] not in index["sources"] or len(read(table["path"])) != table["count"]:
            raise ValueError("Missing source or wrong table row count")
    games = collections.Counter()
    for gid, name in index["games"].items():
        detail = read(name)
        if (detail["season"], detail["segment"], detail["game"]) != (season, segment, gid):
            raise ValueError("Game identity mismatch")
        for k, data in detail["tables"].items():
            games[k] += 1
            if any((row.get("GAME_ID") or row.get("gameId")) != gid for row in data):
                raise ValueError("Row in wrong game file")
    for pid, metrics in index.get("provider_sources",{}).items():
        for key, source in metrics.items():
            if key not in index["players"].get(pid,{}) or len(source.get("sha256",""))!=64 or not source.get("provider"):
                raise ValueError("Provider provenance missing or detached")
    pairs = read(index["pairs"]) if index["pairs"] else {"rows": [], "teams": index.get("lineup_checks",{})}
    return {"sources": len(index["sources"]), "tables": len(index["tables"]), "players": len(index["players"]),
            "teams": len(index["teams"]), "games": len(index["games"]), "games_by_feed": dict(games),
            "pairs": len(pairs["rows"]), "lineup_checks": pairs["teams"], "lineup_candidates": index.get("lineup_candidates",{}),
            "metric_source_counts": index.get("metric_source_counts",{}),
            "provider_metrics": sum(len(v) for v in index.get("provider_sources",{}).values()),
            "season_metrics": dict(collections.Counter(k for row in index["players"].values() for k in row))}


def inventory(db, static, plans, scope):
    s, t = scope
    requests = {}
    for r in db.execute("""SELECT r.*, a.request_id AS active FROM nba_api_requests r
                           LEFT JOIN nba_api_active a ON a.request_id=r.request_id
                           WHERE r.season=? AND r.season_type=? ORDER BY r.started_at,r.rowid""", scope):
        label = r["endpoint_key"] + "/" + r["variant_key"]
        request = requests.setdefault(label, {})
        request.update(last_status=r["status"], error=r["error"][:240])
        if r["active"]:
            request.update(rows=r["row_count"], hash=r["response_sha256"], active=True)
    expected = {p.key + "/" + v["key"] for p in plans if p.enabled and s >= p.first_season
                for v in c.variants_for(p, s, t, db, full=True)}
    expected.update(label for label in requests if label.startswith("lineups/"))
    states = collections.Counter()
    for label in sorted(expected):
        info = requests.get(label, {})
        state = "populated" if info.get("active") else info.get("last_status", "unrequested")
        if state == "success":
            state = "inactive"
        if label.startswith("lineups/") and info.get("rows", 0) >= 2000:
            state = "row_limit"
        states[state] += 1
        if info:
            info["state"] = state
    metrics = {key: n for key, n in db.execute("""SELECT metric_key,count(distinct player_id)
        FROM nba_api_metric_values WHERE season=? AND season_type=? GROUP BY metric_key""", scope)}
    active = {r[0]:r[1] for r in db.execute("""SELECT a.request_id,q.response_sha256 FROM nba_api_active a
        JOIN nba_api_requests q USING(request_id) WHERE a.season=? AND a.season_type=?""", scope)}
    path = static/"modern"/s/t/"index.json"
    if path.exists() or any(not key.startswith("combine/") and info.get("active") for key,info in requests.items()):
        if not path.exists() or {k:v["sha256"] for k,v in json.loads(path.read_bytes())["sources"].items()} != active:
            raise ValueError(f"Published request hashes disagree with SQLite for {s} {t}")
    counts = dict(db.execute("""SELECT grain,count(*) FROM nba_api_facts
                                WHERE season=? AND season_type=? GROUP BY grain""", scope))
    return {"season": s, "segment": t, "expected": len(expected), "states": dict(states),
            "requests": requests, "unrequested": sorted(expected - set(requests)), "facts": counts,
            "metrics": metrics, "publication": verified_index(static/"modern"/s/t/"index.json", s, t)}


def audit(db_path, static, output, plans, warehouse=None, scope_years=None):
    output.mkdir(parents=True, exist_ok=True)
    frontend = output / "react-metric-counts.json"
    subprocess.run(["node", str(c.ROOT/"experimental/arcside-react/scripts/phase4_metric_gaps.mjs"),
                    str(static), str(frontend)], check=True)
    react = json.loads(frontend.read_bytes())
    by_key = {(x["season"], x["segment"]): x for x in react["coverage"]}
    with c.sqlite3.connect(db_path.resolve().as_uri()+"?mode=ro", uri=True) as db:
        db.row_factory = c.sqlite3.Row
        integrity = [r[0] for r in db.execute("PRAGMA quick_check")]
        foreign = db.execute("PRAGMA foreign_key_check").fetchone()
        inconsistent = db.execute("""SELECT count(*) FROM nba_api_active a JOIN nba_api_requests q USING(request_id)
            WHERE q.row_count<>(SELECT count(*) FROM nba_api_raw_rows r WHERE r.request_id=q.request_id)
               OR q.row_count<>(SELECT sum(row_count) FROM nba_api_result_sets z WHERE z.request_id=q.request_id)
               OR q.result_set_count<>(SELECT count(*) FROM nba_api_result_sets z WHERE z.request_id=q.request_id)
               OR q.status<>'success'""").fetchone()[0]
        if integrity != ["ok"] or foreign or inconsistent:
            raise ValueError("NBA warehouse integrity check failed")
        scopes = [inventory(db, static, plans, (c.season_label(y), t))
                  for y in (scope_years or range(1996, 2026)) for t in ("regular", "playoffs")]
        rows = db.execute("""SELECT count(*),sum(row_count) FROM nba_api_requests
                             WHERE status='success' AND season<='2025-26'""").fetchone()
        data = {"contract": "arcside-phase4-audit-v1", "cutoff": "2025-26", "integrity": integrity[0],
                "requests_with_rows": rows[0], "raw_rows_in_successes": rows[1],
                "catalog": len(react["keys"]), "metric_contracts": react.get("metricContracts",[]), "scopes": scopes, "react": react["coverage"],
                "canonical_audit": warehouse, "canonical_status": "audited locally" if warehouse else "unavailable"}
    atomic(output/"phase4-gaps.json", json.dumps(data, indent=2).encode())
    lines = ["# Phase 4 NBA data coverage through 2025–26", "",
             f"SQLite integrity passed. The audit covers {data['catalog']} registered metrics.",
             "A metric counts once if any player has a finite value. Player counts by metric are in the JSON report.",
             "The NBA column uses official totals and the React metric resolver. The v5 column uses the local historical files after matching by NBA ID.",
             "A dash means the relevant files were unavailable. Empty responses and league results at the lineup row limit remain open.",
             "", "| Season | Segment | Requests with rows | Empty | At row limit | Unrequested | NBA metrics | v5 metrics | Game files | Pair rows |",
             "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for row in reversed(scopes):
        s, t = row["season"], row["segment"]
        info = by_key.get((s, t), {})
        counts = collections.Counter(row["states"])
        pub = row["publication"] or {}
        lines.append(f"| {s} | {t} | {counts['populated']+counts['row_limit']}/{row['expected']} | "
                     f"{counts['empty']} | {counts['row_limit']} | {counts['unrequested']} | "
                     f"{info.get('nba',{}).get('metrics','—')} | {info.get('merged',{}).get('metrics','—')} | "
                     f"{pub.get('games','—')} | {pub.get('pairs','—')} |")
    for row in scopes:
        if row["season"] != "2025-26":
            continue
        t = row["segment"]
        info = by_key.get(("2025-26", t), {})
        lines += ["", f"## 2025–26 {t}", ""]
        for key, name in (("nba", "NBA source"), ("supplemented","NBA plus authorized/local providers"), ("merged", "Local merged")):
            if key in info:
                delivery=info[key].get("delivery",{})
                lines += [f"### {name} metrics without a value", "", ", ".join(info[key]["absent"]) or "None", "",
                          f"Resolver delivery: {delivery.get('resolved',0)}/{delivery.get('published',0)} linked published values resolve; "
                          f"{delivery.get('missing',0)} missing and {delivery.get('shadowed',0)} use an alternative value; "
                          f"{len(delivery.get('unlinkedPlayers',[]))} NBA players not linked.", ""]
        lines += ["### Source exceptions", ""]
        for name, item in sorted(row["requests"].items()):
            if item.get("state") != "populated" or item.get("last_status") != "success":
                lines.append(f"- {name} · {item.get('state', item['last_status'])} {item['error']}".strip())
        for team, result in (row["publication"] or {}).get("lineup_checks", {}).items():
            if result != "verified":
                lines.append(f"- Team {team} · {result}")
    lines += ["", "## Historical warehouse", ""]
    if warehouse:
        lines += [f"Canonical games {warehouse['canonicalGameCount']:,} · Published games {warehouse['publishedIndexRows']:,}",
                  f"Duplicate game keys {warehouse['duplicateGameKeys']}",
                  f"Captured games missing from publication {sum(v.get('missingFromPublishedIndex',0) for v in warehouse['capturedTraditionalGameLogs'])}"]
    else:
        lines += ["Local v5 game files and the canonical database were unavailable for comparison."]
    atomic(output/"phase4-gaps.md", ("\n".join(lines)+"\n").encode())
    dashboard(data, static, output)
    return data


def source_needed(key):
    if key in ("per","bpm","obpm","dbpm","vorp","ws","ows","dws"):
        return "Check the historical advanced-stat archive and match its player IDs."
    if key in ("epm","lebron","darko","rapm","la_rapm","warv"):
        return "Obtain the named provider or a documented model with verified inputs."
    if key in ("games_missed_injury","injury_events","days_missed","injury_rate","availability_pct","suspensions"):
        return "Match dated injury, discipline and roster eligibility records to games."
    if key.endswith("_fouls") or "buzzer" in key or key in ("ejections","disqualifications","heaves_pg"):
        return "Verify complete event logs, clock data and player attribution."
    if key == "transition_defense_ppp":
        return "Player defensive transition data is empty. Team rates cannot supply this field."
    if key.startswith("midrange_dfg"):
        return "Obtain primary defender assignments for midrange attempts. Opponent zones only show who was on court."
    if key in ("drive_gravity","shot_gravity"):
        return "Acquire the specific gravity split. The overall gravity score cannot supply it."
    if key in ("screens_set_pg","screens_used_pg","backdoor_cut_pg","v_cut_pg","l_cut_pg"):
        return "Match player-level screen or cut events to games, including actions that did not lead to a shot."
    if key in ("halfcourt_frequency","halfcourt_fg_pct"):
        return "Classify possessions as half court or transition and reconcile attempts and makes against the box score."
    if key in ("blitz_trap_escape_rate","double_team_escape_rate","triple_team_escape_rate","panic_turnover_rate"):
        return "Identify pressure events and their outcomes from possession-level tracking or tagged video."
    if key in ("contest_distance","closeout_speed","deterrence_rate","help_defense_pg","switch_attrition_rate","blow_by_rate","anticipation"):
        return "Obtain defender locations and matchup events with a reviewed definition for this defensive measure."
    if key == "tap_outs_pg":
        return "Identify intentional rebound tips from event tags and attribute them to the player."
    if key in ("pass_windows_opened","passing_decision_time","driving_decision_time","scoring_decision_time","freeze_time","whistle_reaction"):
        return "Define the start and end events and validate against time-synchronized ball and player tracking."
    return "Check the matching NBA measure for this season, player ID and eligible sample."


def dashboard(data, static, output):
    if __package__:
        from .audit_nba_api_metric_coverage import parse_metric_catalog
    else:
        from audit_nba_api_metric_coverage import parse_metric_catalog
    catalog = parse_metric_catalog(c.ROOT/"lib/services/nba_stats_metric_catalog.dart")
    metrics = [{"key": row["key"], "description": row["label"], "group": row["group"],
                "need": source_needed(row["key"])} for row in catalog]
    expected_keys = {row["key"] for row in metrics}
    if len(expected_keys) != data["catalog"] or any(
        set(record[key]["counts"]) != expected_keys
        for record in data["react"] for key in ("original", "merged", "nba", "supplemented") if key in record):
        raise ValueError("React numeric and original metric catalogs disagree")
    names = {}
    for scope in data["scopes"]:
        s, t = scope["season"], scope["segment"]
        index = static/"modern"/s/t/"index.json"
        if index.is_file():
            names[s+"|"+t] = {k:v.get("abbr") for k,v in json.loads(index.read_bytes())["teams"].items()}
    review = json.loads((c.ROOT/"docs/data/phase4_official_boxscore_review.json").read_bytes())
    view = dict(data, canonical_audit=None, names=names, metrics=metrics, review=review["games"])
    template = Path(__file__).with_name("phase4_audit_template.html").read_text()
    payload = json.dumps(view, separators=(",", ":")).replace("<", "\\u003c")
    atomic(output/"phase4-gaps.html", template.replace("__AUDIT_DATA__", payload).encode())
