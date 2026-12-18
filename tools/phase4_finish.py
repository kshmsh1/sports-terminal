#!/usr/bin/env python3
"""Resume NBA data acquisition, publish sidecars, and report evidence through 2025-26."""
import argparse
from contextlib import closing
import dataclasses
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import uuid
import zipfile

if __package__:
    from . import collect_nba_api_modern_stats as c
    from . import phase4_modern_audit, phase4_publish_modern, phase4_provider_metrics, phase4_event_metrics
else:
    import collect_nba_api_modern_stats as c
    import phase4_modern_audit, phase4_publish_modern, phase4_provider_metrics, phase4_event_metrics

STATIC = c.ROOT/"web/data/nba_static"
COVERAGE = c.ROOT/"experimental/arcside-react/evidence/coverage"
ARCHIVE = "Arcside-NBA-through-2025-26"
SNAPSHOT = c.ROOT/"docs/data/phase4_snapshot.json"
BOTH = ["regular", "playoffs"]
LATEST = "2025-26"


def find_snapshot():
    for folder in (Path.home()/"Downloads", c.ROOT/"data/warehouse"):
        for name in (ARCHIVE+".zip", ARCHIVE):
            if (folder/name).exists():
                return folder/name
    return None


def import_snapshot(path, database, plans, version, manifest=SNAPSHOT):
    """Read only the named JSON payloads. Verify the complete content before writing."""
    import contextlib
    meta = json.loads(manifest.read_bytes())
    plan_map = {p.key: p for p in plans}
    with contextlib.ExitStack() as stack:
        if path.is_dir():
            names = sorted(p.name for p in path.glob("*.json"))
            read = lambda name: (path/name).read_bytes()
        else:
            z = stack.enter_context(zipfile.ZipFile(path))
            names = sorted(z.namelist())
            if any(file.file_size > 40_000_000 for file in z.infolist()):
                raise ValueError("Oversized response")
            read = z.read
        if len(names) != meta["responses"] or len(set(names)) != len(names):
            raise ValueError("Wrong number of NBA responses")
        check = hashlib.sha256()
        hashes = {}
        for name in names:
            if Path(name).name != name or not name.endswith(".json"):
                raise ValueError("Unexpected archive member")
            digest = hashlib.sha256(read(name)).digest()
            hashes[name] = digest
            check.update(name.encode()+digest)
        if check.hexdigest() != meta["content_sha256"]:
            raise ValueError("NBA snapshot checksum mismatch")
        rid = "snapshot_" + uuid.uuid4().hex[:16]
        with closing(c.connect(database)) as db, db:
            c.init_db(db)
            db.execute("""INSERT INTO nba_api_collection_runs(run_id,started_at,status,package_version,plan_version,notes)
                          VALUES(?,?,'running',?,?,?)""", (rid, c.now_iso(), c.package_version(), version, check.hexdigest()))
            db.commit()
            loaded = empty = 0
            for i, name in enumerate(names, 1):
                raw = read(name)
                if hashlib.sha256(raw).digest() != hashes[name]:
                    raise ValueError("Changed response")
                ts, season, segment, key, variant, kwargs, payload = json.loads(raw)
                c.season_start(season)
                plan = plan_map[key]
                if segment not in BOTH or season < plan.first_season:
                    raise ValueError("Invalid snapshot scope")
                if c.cached(db, plan, season, segment, variant, kwargs):
                    continue
                if db.execute("""SELECT 1 FROM nba_api_requests WHERE status='empty' AND
                        season=? AND season_type=? AND endpoint_key=? AND variant_key=? AND started_at=?""",
                              (season, segment, key, variant, ts)).fetchone():
                    continue
                _, count, _ = c.archive_response(db, request_id="req_"+uuid.uuid4().hex[:20], run_id=rid,
                    plan=plan, season=season, season_type=segment, variant_key=variant,
                    kwargs=kwargs, payload=payload, started_at=ts)
                loaded += int(count > 0)
                empty += int(count == 0)
                if i % 50 == 0:
                    print(f"Snapshot {i}/{len(names)}", flush=True)
            db.execute("""UPDATE nba_api_collection_runs SET completed_at=?,status=?,request_count=?,
                          success_count=? WHERE run_id=?""",
                       (c.now_iso(), "partial" if empty else "success", loaded+empty, loaded, rid))
        return {"populated": loaded, "empty": empty, "skipped": len(names)-loaded-empty}


def verify_history(database, static, output, apply):
    if not (database.is_file() and (static/"games/index.json").is_file() and (static/"manifest.json").is_file()):
        return None
    if __package__:
        from . import phase4_recover_capture_games as recovery, phase4_publish_recovered_games as publish, phase4_warehouse_audit as history
    else:
        import phase4_recover_capture_games as recovery, phase4_publish_recovered_games as publish, phase4_warehouse_audit as history
    if apply:
        with sqlite3.connect(database.resolve().as_uri()+"?mode=ro", uri=True) as db:
            preview = recovery.recover_capture_games(db, static, reviewed_only=True)
        if preview["counts"].get("qualified_missing_games"):
            subprocess.run([sys.executable, str(c.ROOT/"tools/phase4_recover_capture_games.py"),
                            "--database", str(database), "--static", str(static), "--reviewed-only",
                            "--apply", "--report", str(output/"reviewed-recovery.json")], check=True)
        pending = publish.refresh(database, static, output)
        if pending["additions"]:
            publish.refresh(database, static, output, apply=True)
    report = history.audit(database, static, verify_details=True, through=LATEST)
    phase4_publish_modern.atomic(output/"phase4-warehouse.json",json.dumps(report,indent=2).encode())
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=c.DEFAULT_DB)
    parser.add_argument("--history", type=Path, default=Path(os.environ.get("SPORTS_TERMINAL_NBA_HISTORY_DB", c.ROOT/"data/warehouse/nba_history.sqlite")))
    parser.add_argument("--static", type=Path, default=STATIC)
    parser.add_argument("--report", type=Path, default=COVERAGE)
    parser.add_argument("--snapshot", type=Path)
    parser.add_argument("--provider-dir",type=Path, default=c.ROOT/"data/warehouse/phase4_provider_metrics")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--online", action="store_true", help="Resume missing NBA requests, stopping on a network failure")
    mode.add_argument("--offline", action="store_true", help="Use the existing SQLite data and optional snapshot only")
    parser.add_argument("--latest-only", action="store_true", help="Restrict online requests to 2025-26; local backfill is unchanged")
    parser.add_argument("--historical-events", action="store_true", help="Rebuild verified historical PBP pairs offline")
    parser.add_argument("--backfill", action="store_true", help="Expand historical years to the complete plan")
    parser.add_argument("--event-backfill",action="store_true",help="Collect missing verified 2025-26 CDN PBP and boxscores after modern feeds")
    parser.add_argument("--full-lineups", action="store_true", help="Fetch capped lineup families separately by team")
    parser.add_argument("--from-season", default="1996-97")
    parser.add_argument("--apply-reviewed-games", action="store_true", help="Back up and append only verified neutral-site games")
    parser.add_argument("--delay", type=float, default=6.0)
    args = parser.parse_args()
    version, package, plans = c.load_plan(c.DEFAULT_PLAN)
    if c.package_version() != package:
        parser.error("Use bash scripts/phase4_finish.sh with the pinned environment")
    years = c.season_range(args.from_season, LATEST)
    args.report.mkdir(parents=True,exist_ok=True)
    check = [c.dry_run_plan(plans, set(), False, LATEST, t, 45) for t in BOTH]
    if any(r["errors"] for r in check):
        raise RuntimeError("Constructor validation failed. Run the collector with --dry-run --check")
    print("Validated both segments with nba_api", package, flush=True)
    source = args.snapshot or (None if args.offline else find_snapshot())
    if source:
        print("Verified snapshot import", import_snapshot(source,args.db,plans,version),flush=True)
    if args.db.exists() or (args.static/"nba_com"/"surfaces").is_dir():
        summary = c.phase4_cache.recover(c,args.db,plans,version,args.static,years[0] if args.backfill else LATEST,
                                        args.report/"phase4-cache.json")
        print("Local cache recovery", summary, flush=True)
    failed = False
    live_blocked = False
    if args.online:
        # Give both segments the high-value unpartitioned feeds before any team fan-out.
        priority = ("league_player_stats","league_team_stats","player_game_logs","gravity",
                    "leverage","shot_quality","defense_overall","tracking","shot_locations",
                    "shot_chart","lineups","on_off")
        early = [p for key in priority for p in plans if p.key==key and key not in ("lineups", "shot_chart", "on_off")]
        early += [dataclasses.replace(p, variants=tuple(v for v in p.variants if v["key"]=="5_base"))
                  for p in plans if p.key=="lineups"]
        # Both segments get a priority endpoint before moving to the next feed.
        early_keys = {p.key for p in early if p.key!="lineups"}
        tasks = [([p], [LATEST], BOTH) for p in early] + [([p for p in plans if p.key not in early_keys], [LATEST], BOTH)]
        if args.backfill and not args.latest_only:
            tasks.append((plans, list(reversed(years[:-1])), BOTH))
        elif not source and not args.latest_only:
            core = [dataclasses.replace(p,variants=tuple(v for v in p.variants if
                    v["key"]=="advanced" or (v["key"]=="base" and p.key=="league_player_stats")))
                    for p in plans if p.key in ("league_player_stats","league_team_stats")]
            core += [p for p in plans if p.key=="combine"]
            tasks.append((core, list(reversed(years[:-1])), BOTH))
        for subset, seasons, segments in tasks:
            if not seasons:
                continue
            result = c.collect(args.db,version,subset,seasons,segments,set(),False,max(args.delay,6.0),
                               0,60,False,args.full_lineups)
            print(result, flush=True)
            failed |= bool(result["failures"])
            if result["blocked"]:
                live_blocked = True
                failed = True
                break
    if not args.db.is_file():
        parser.error("No existing NBA Stats archive")
    result = c.materialize(args.db, plans=plans)
    failed |= bool(result["warnings"])
    print(result,flush=True)
    with closing(c.connect(args.db)) as db:
        providers = phase4_provider_metrics.ingest(c,db,args.provider_dir)
        local_providers=phase4_provider_metrics.recover_canonical(c,db,args.history)
        print("Historical advanced-stat recovery",local_providers,flush=True)
        event_metrics=phase4_event_metrics.recover(db,args.history) if args.historical_events else {"status":"not requested"}
        print("Historical event metric recovery", event_metrics, flush=True)
        phase4_publish_modern.atomic(args.report/"phase4-providers.json",json.dumps(
            {"exports":providers,"canonical":local_providers,"event_metrics":event_metrics},indent=2).encode())
        print("Alternative provider exports",providers,flush=True)
        failed |= any("error" in row for row in providers)
        identities=phase4_publish_modern.identity_map(args.history)
        for scope in db.execute("""SELECT DISTINCT season,season_type FROM nba_api_active
            WHERE season<=? AND endpoint_key<>'combine' ORDER BY season,season_type""", (LATEST,)).fetchall():
            result = phase4_publish_modern.publish(db,args.static,tuple(scope),identities)
            print(*scope, "players", result.get("players"), "games",result.get("games"), flush=True)
    canonical = None
    try:
        canonical = verify_history(args.history,args.static,args.report,args.apply_reviewed_games)
    except Exception as exc:
        print(f"Historical warehouse verification failed: {exc}",file=sys.stderr)
        failed = True
    if args.historical_events:
        if args.history.is_file():
            result = subprocess.run([sys.executable, str(c.ROOT/"tools/phase4_materialize_with_without.py"),
                            "--database", str(args.history), "--static", str(args.static),
                            "--report", str(args.report/"phase4-historical-pairs.json"), "--publish"], check=False)
            failed |= bool(result.returncode)
        else:
            print("Historical PBP unavailable: canonical warehouse missing", flush=True)
            failed = True
    if args.event_backfill and args.history.is_file():
        if __package__:
            from . import phase4_collect_nba_pbp as events, phase4_materialize_live_nba_pbp as q1
        else:
            import phase4_collect_nba_pbp as events
            import phase4_materialize_live_nba_pbp as q1
        for segment in BOTH:
            for kind in ("pbp","boxscore"):
                capture = events.collect(args.history,LATEST,segment,args.static/"nba_com/pbp_live",
                    args.report/f"phase4-events-{segment}-{kind}.json",
                    fetch=args.online and not live_blocked,delay=max(6,args.delay),kind=kind,
                    spacing_db=args.db)
                counts=capture["counts"]
                print("Event coverage",segment,kind,counts,flush=True)
                if counts["rate_limited"] or counts["failed"] or capture.get("retry_after_seconds"):
                    live_blocked=True
                failed |= bool(counts["rate_limited"] or counts["failed"] or counts["unattempted"] or counts["not_found"])
            with closing(sqlite3.connect(args.history.resolve().as_uri()+"?mode=ro",uri=True)) as historical:
                rows,coverage=q1.materialize(historical,args.static,LATEST,segment)
            phase4_publish_modern.atomic(args.report/f"phase4-event-q1-{segment}.json",
                json.dumps({"coverage":coverage,"pair_rows":len(rows),"scope":"verified Q1 only"},indent=2).encode())
    elif args.event_backfill:
        print("Event backfill unavailable: canonical warehouse missing",flush=True)
        failed=True
    data = phase4_modern_audit.audit(args.db,args.static,args.report,plans,canonical)
    print("Audit", args.report/"phase4-gaps.md")
    print("Canonical warehouse",data["canonical_status"])
    for row in data["scopes"][-2:]:
        print(row["season"],row["segment"],row["states"], len(row["metrics"]),"materialized metrics")
        failed |= args.online and any(row["states"].get(x) for x in ("failure","running","inactive","unrequested"))
    if canonical:
        failed |= bool(canonical["duplicateGameKeys"] or any(
            any(row.get(k) for k in ("canonical_missing_from_index", "canonical_player_detail_not_flagged",
                "missing_or_unsafe_detail_file", "invalid_detail_file", "flagged_missing_detail_reference"))
            for row in canonical["gameCoverage"]))
    for scope in data["react"]:
        if scope["season"] == LATEST:
            view = scope.get("merged",scope.get("supplemented",scope.get("nba",{})))
            print(LATEST,scope["segment"],"available",view.get("metrics"),"of",data["catalog"])
            delivery=view.get("delivery",{})
            print("React delivery", {k:v for k,v in delivery.items() if k not in ("conflictExamples","unlinkedPlayers","unlinkedMetrics","conflictsBySource","sampleExceptions")},
                  "unlinked NBA players",len(delivery.get("unlinkedPlayers",[])),flush=True)
        for tag in ("nba","supplemented","merged"):
            failed |= bool(scope.get(tag,{}).get("delivery",{}).get("missing"))
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
