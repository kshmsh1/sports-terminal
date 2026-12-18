"""Recover assisted/unassisted field-goal points from local historical events.

Only publish a full season sample after matching every player's NBA game log,
field-goal attempts/makes, made threes and credited assists. No network access.
"""
import collections
import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

try:
    from tools import phase4_materialize_with_without as pbp, phase4_provider_metrics as providers
except ModuleNotFoundError:
    import phase4_materialize_with_without as pbp
    import phase4_provider_metrics as providers

FIELDS = ("FGM", "FGA", "FG3M", "AST")


def game_counts(events, game, logs):
    """Require exact full game reconciliation, including the assister identity."""
    try:
        unique = {}
        for event in events:
            n = int(pbp.field(event, "eventnum"))
            if n in unique and unique[n] != event:
                return None
            unique[n] = event
        events = [unique[n] for n in sorted(unique)]
        if not pbp.scoreboard_is_valid(events, game["away_score"], game["home_score"]):
            return None
        periods = collections.defaultdict(list)
        counts = collections.defaultdict(collections.Counter)
        previous = (0, 0)
        for event in events:
            periods[int(pbp.field(event, "period"))].append(event)
            score = pbp.score_tuple(pbp.field(event, "score"))
            change = (score[0]-previous[0],score[1]-previous[1]) if score else (0,0)
            delta = sum(change)
            if score is not None:
                previous = score
            kind = pbp.event_type(event)
            if kind not in (1, 2):
                continue
            pid = pbp.ident(pbp.field(event, "player1_id"))
            team = pbp.ident(pbp.field(event, "player1_team_id"))
            if pid not in logs or team != str(logs[pid]["TEAM_ID"]):
                return None
            counts[pid]["FGA"] += 1
            if kind == 2:
                if delta:
                    return None
                continue
            if delta not in (2, 3) or (team==pbp.ident(game["home_nba_id"]) and change[1]!=delta) or (team==pbp.ident(game["away_nba_id"]) and change[0]!=delta):
                return None
            counts[pid]["FGM"] += 1
            counts[pid]["FG3M"] += int(delta == 3)
            assister = pbp.ident(pbp.field(event, "player2_id"))
            if assister and assister != "0":
                if assister == pid or assister not in logs or str(logs[assister]["TEAM_ID"]) != team or pbp.ident(pbp.field(event,"player2_team_id"))!=team:
                    return None
                counts[assister]["AST"] += 1
                counts[pid]["assisted"] += delta
            else:
                counts[pid]["unassisted"] += delta
        if not periods or set(periods) != set(range(1, max(periods)+1)) or max(periods) < 4:
            return None
        for period, rows in periods.items():
            if pbp.event_type(rows[0]) != 12 or pbp.event_type(rows[-1]) != 13:
                return None
            _, issue = pbp.period_event_diagnostics(rows, 720 if period<=4 else 300)
            if issue:
                return None
        if any(counts[pid][key] != log.get(key) for pid,log in logs.items() for key in FIELDS):
            return None
        return counts
    except (KeyError, ValueError, TypeError):
        return None


def recover(db, history):
    if not Path(history).is_file():
        return {"status":"history unavailable","rows":0}
    providers.init(db)
    db.commit()
    scope_logs = collections.defaultdict(dict)
    ambiguous = set()
    for row in db.execute("""SELECT season,season_type,game_id,player_id,payload_json
        FROM nba_api_facts WHERE endpoint_key='player_game_logs' AND variant_key='base'
        AND grain='player_game' AND season<='2025-26'"""):
        scope = row["season"], row["season_type"]
        gid = pbp.ident(row["game_id"])
        bucket = scope_logs[scope].setdefault(gid,{})
        if row["player_id"] in bucket:
            ambiguous.add((*scope,gid))
        bucket[row["player_id"]] = json.loads(row["payload_json"])
    if not scope_logs:
        return {"status":"NBA game logs unavailable","rows":0}
    report = collections.Counter()
    try:
        with closing(sqlite3.connect(Path(history).resolve().as_uri()+"?mode=ro", uri=True)) as local:
            local.row_factory = sqlite3.Row
            table = pbp.source_pbp_table(local)
            catalog = {gid:g for gid,g in pbp.load_game_catalog(local).items()
                       if gid in scope_logs.get((g["season"],g["segment"]),{})}
            seen, totals = collections.Counter(), collections.defaultdict(collections.Counter)
            evidence = collections.defaultdict(hashlib.sha256)
            for game, events in pbp.iter_game_events(local,table,catalog):
                scope = game["season"],game["segment"]
                gid = pbp.ident(game["nba_game_id"])
                logs = scope_logs[scope][gid]
                if (*scope,gid) in ambiguous:
                    report["games_rejected"]+=1
                    continue
                counts = game_counts(events,game,logs)
                report["games_examined"] += 1
                if counts is None:
                    report["games_rejected"] += 1
                    continue
                report["games_reconciled"] += 1
                for pid in logs:
                    key = (*scope,pid)
                    seen[key] += 1
                    totals[key].update(counts[pid])
                    evidence[key].update(json.dumps([gid,counts[pid]],sort_keys=True).encode())
    except (ValueError, sqlite3.Error) as exc:
        return {"status":"historical PBP unavailable","error":str(exc),"rows":0}
    with db:
        # Invalidate prior derived results when the sample has changed.
        db.execute("DELETE FROM phase4_provider_metrics WHERE provider='local-canonical:wyatt-scoring-v1'")
        for row in db.execute("""SELECT season,season_type,player_id,payload_json FROM nba_api_facts
                    WHERE endpoint_key='league_player_stats' AND variant_key='base' AND grain='player_season'""").fetchall():
            key = row["season"],row["season_type"],row["player_id"]
            base = json.loads(row["payload_json"])
            gp = base.get("GP")
            if not gp or seen[key]!=gp or any(totals[key][k]!=base.get(k) for k in FIELDS):
                continue
            if totals[key]["assisted"]+totals[key]["unassisted"]+base.get("FTM",-1)!=base.get("PTS"):
                continue
            meta=json.dumps({"source_url":"local:wyatt_nbadb/play_by_play+NBA/player_game_logs",
                "version":"wyatt-scoring-v1","definition":"Made field-goal points classified by explicit credited assist, reconciled by game and season; excludes free throws",
                "basis":"season_segment"})
            for k in ("assisted","unassisted"):
                report["rows"]+=db.execute("INSERT OR IGNORE INTO phase4_provider_metrics VALUES (?,?,?,?,?,?,?,?,?)",
                    (*key,k+"_ppg",totals[key][k]/gp,gp,"local-canonical:wyatt-scoring-v1",meta,evidence[key].hexdigest())).rowcount
    return {"status":"audited","rows":0,**report}
