"""Import explicitly authorized, source-native season metrics without contacting providers.

Local exports are retained separately from NBA request facts. Never infer player IDs
from names, convert a projection into a season average, or substitute another model.
"""
import hashlib
import json
import math
from pathlib import Path
from urllib.parse import urlparse

ALLOWED = {
    "basketball-reference": {"per", "bpm", "obpm", "dbpm", "vorp", "ws", "ows", "dws"},
    "dunks-and-threes": {"epm"},
    "bball-index": {"lebron"},
    "darko": {"darko"},
    "reviewed-events": {"technical_fouls", "shooting_fouls", "offensive_fouls",
                        "defensive_fouls", "other_fouls", "ejections", "disqualifications",
                        "game_buzzer_beaters", "quarter_buzzer_beaters", "shot_clock_buzzer_beaters"},
    "reviewed-availability": {"availability_pct", "games_missed_injury", "injury_events",
                              "days_missed", "injury_rate", "suspensions"},
    "reviewed-measurements": {"wingspan", "standing_reach", "hand_length", "hand_width",
                              "standing_jump", "max_vertical_jump"},
}
COUNTS = ALLOWED["reviewed-events"] | {"games_missed_injury","injury_events","days_missed","suspensions"}
RATES = {"availability_pct","injury_rate"}


def init(db):
    db.execute("""CREATE TABLE IF NOT EXISTS phase4_provider_metrics (
      season TEXT, segment TEXT, player_id TEXT, metric TEXT, value REAL NOT NULL,
      gp INTEGER NOT NULL, provider TEXT NOT NULL, provenance TEXT NOT NULL,
      sha256 TEXT NOT NULL, PRIMARY KEY(season,segment,player_id,metric))""")


def ingest(c, db, folder):
    """Atomic per export; failures stay visible and do not replace previous values."""
    init(db)
    db.commit()
    results = []
    for file in sorted(Path(folder).glob("*.json")):
        try:
            raw = file.read_bytes()
            digest = hashlib.sha256(raw).hexdigest()
            obj = json.loads(raw)
            provider = obj["provider"]
            s,t = obj["season"],obj["segment"]
            c.season_start(s)
            if not "1996-97"<=s<="2025-26" or t not in c.SEASON_TYPE_LABELS:
                raise ValueError("Unsupported scope")
            if obj["authorized"] is not True or obj["basis"] != "season_segment":
                raise ValueError("Authorization and season-segment basis required")
            if not all(isinstance(obj[k],str) and obj[k].strip() for k in ("source_url","version","definition")):
                raise ValueError("Incomplete provenance")
            if urlparse(obj["source_url"]).scheme != "https":
                raise ValueError("HTTPS source URL required")
            allowed = ALLOWED[provider]
            bases = {r["player_id"]:json.loads(r["payload_json"])["GP"] for r in db.execute(
                """SELECT * FROM nba_api_facts WHERE season=? AND season_type=?
                   AND endpoint_key='league_player_stats' AND variant_key='base' AND grain='player_season'""",(s,t))}
            seen = set()
            rows = []
            provenance = json.dumps({k:obj[k] for k in ("source_url","version","definition","basis")},sort_keys=True)
            for row in obj["rows"]:
                pid, gp, k, v = str(row["nba_id"]),row["gp"],row["metric"],row["value"]
                if not c.ident(pid) or type(gp) is not int or gp<=0 or bases.get(pid)!=gp:
                    raise ValueError("Player/sample does not match NBA totals")
                if k not in allowed or (pid,k) in seen or isinstance(v,bool) or not isinstance(v,(int,float)) or not math.isfinite(v):
                    raise ValueError("Duplicate, unsupported or nonfinite metric")
                if (k in COUNTS and (v<0 or int(v)!=v)) or (k in RATES and not 0<=v<=1):
                    raise ValueError("Incorrect metric units")
                if provider=="reviewed-measurements" and v<=0:
                    raise ValueError("Nonpositive measurement")
                seen.add((pid,k))
                rows.append((s,t,pid,k,v,gp,provider,provenance,digest))
            if not rows:
                raise ValueError("Empty export")
            with db:
                for row in rows:
                    old = db.execute("""SELECT provider FROM phase4_provider_metrics
                         WHERE season=? AND segment=? AND player_id=? AND metric=?""",row[:4]).fetchone()
                    if old and old[0]!=provider and not old[0].startswith("local-canonical:"):
                        raise ValueError("Conflicting providers for same field")
                    db.execute("INSERT OR REPLACE INTO phase4_provider_metrics VALUES (?,?,?,?,?,?,?,?,?)",row)
            results.append({"file":file.name,"rows":len(rows),"sha256":digest})
        except (OSError,ValueError,TypeError,KeyError,AttributeError) as exc:
            results.append({"file":file.name,"error":str(exc)})
    return results


def augment(db, scope, bases, players):
    init(db)
    sources={}
    for r in db.execute("SELECT * FROM phase4_provider_metrics WHERE season=? AND segment=? ORDER BY player_id,metric",scope):
        pid,k=r["player_id"],r["metric"]
        if bases.get(pid,{}).get("GP")!=r["gp"] or k in players.get(pid,{}):
            continue
        players.setdefault(pid,{})[k]=r["value"]
        sources.setdefault(pid,{})[k]={"provider":r["provider"],"sha256":r["sha256"],
                                        **json.loads(r["provenance"])}
    return sources


def recover_canonical(c, db, history):
    """Recover actual local historical advanced fields, with exact total reconciliation."""
    import sqlite3
    import collections
    from contextlib import closing
    if not Path(history).is_file():
        return {"status":"canonical warehouse unavailable","rows":0}
    init(db)
    db.commit()
    fields=sorted(ALLOWED["basketball-reference"])
    query=",".join("f."+k for k in fields)
    bases={(r["season"],r["season_type"],r["player_id"]):json.loads(r["payload_json"])
           for r in db.execute("""SELECT * FROM nba_api_facts WHERE grain='player_season'
                 AND endpoint_key='league_player_stats' AND variant_key='base'""")}
    groups=collections.defaultdict(list)
    with closing(sqlite3.connect(Path(history).resolve().as_uri()+"?mode=ro",uri=True)) as local:
        local.row_factory=sqlite3.Row
        try:
            for r in local.execute(f"""SELECT f.fact_key,f.season_id,f.season_type,p.nba_id,
                 f.team_abbreviation,f.games,f.fga,f.pts,f.provenance_json,{query}
                 FROM canon_fact_player_season f JOIN canon_dim_player p USING(player_key)
                 WHERE f.league_id='NBA' AND f.season_id BETWEEN '1996-97' AND '2025-26'
                 AND p.nba_id IS NOT NULL
                 AND p.nba_id IN (SELECT nba_id FROM canon_dim_player GROUP BY nba_id HAVING count(*)=1)"""):
                key=(r["season_id"],r["season_type"],str(r["nba_id"]))
                base=bases.get(key)
                if not base or not base.get("GP") or any(r[field]!=base.get(stat)
                    for field,stat in (("games","GP"),("fga","FGA"),("pts","PTS"))):
                    continue
                # A full sample for a traded player must be an explicit combined total.
                if base.get("TEAM_COUNT",1)>1 and not (r["team_abbreviation"]=="TOT"
                    or str(r["team_abbreviation"]).endswith("TM")):
                    continue
                groups[key].append(dict(r))
        except sqlite3.OperationalError as exc:
            return {"status":"canonical schema unavailable","error":str(exc),"rows":0}
    count=0;ambiguous=0
    with db:
        for key, rows in groups.items():
            if len(rows)!=1:
                ambiguous+=1
                continue
            row=rows[0]
            provenance=json.loads(row["provenance_json"])
            for k in fields:
                value=row[k]
                source=provenance.get(k)
                if source not in ("sumitro_bref_history","gonzalo_all_time") or not isinstance(value,(float,int)) or not math.isfinite(value):
                    continue
                digest=hashlib.sha256(json.dumps(row,sort_keys=True).encode()).hexdigest()
                meta=json.dumps({"source_url":"local:canon_fact_player_season/"+row["fact_key"],
                    "version":source,"definition":"Native historical "+k,"basis":"season_segment"})
                count+=db.execute("INSERT OR IGNORE INTO phase4_provider_metrics VALUES (?,?,?,?,?,?,?,?,?)",
                    (*key,k,value,int(row["games"]),"local-canonical:"+source,meta,digest)).rowcount
    return {"status":"audited","rows":count,"ambiguous_samples":ambiguous}
