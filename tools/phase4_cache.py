"""Replay verified local captures and persist live collection limits."""
import ast
import hashlib
import json
import random
import sqlite3
import time
import uuid
from email.utils import parsedate_to_datetime


def reserve(db, delay):
    """Reserve before sending so concurrent processes and restarts share the limit."""
    db.execute("""CREATE TABLE IF NOT EXISTS nba_api_budget
        (started REAL PRIMARY KEY, resume REAL, failures INTEGER)""")
    db.execute("BEGIN IMMEDIATE")
    now = time.time()
    last = db.execute("SELECT * FROM nba_api_budget ORDER BY started DESC LIMIT 1").fetchone()
    if last and last[1] > now:
        db.rollback()
        return last[1] - now
    times = [r[0] for r in db.execute(
        "SELECT started FROM nba_api_budget WHERE started>? ORDER BY started DESC", (now-86400,))]
    wait = max([0] + [times[n-1]+window-now for n, window in ((8,1800),(24,86400)) if len(times)>=n])
    if wait > 0:
        db.rollback()
        return wait
    # A crashed process leaves a conservative reservation.
    db.execute("INSERT INTO nba_api_budget VALUES (?,?,?)", (now, now+max(delay,900), last[2] if last else 0))
    db.commit()
    return 0


def finish_attempt(db, delay, error=None):
    response = getattr(error, "response", None)
    status = getattr(response, "status_code", None)
    retry = getattr(response, "headers", {}).get("Retry-After", "")
    now = time.time()
    gap = max(15, delay) + random.uniform(0, 8)
    started, failures = db.execute(
        "SELECT started, failures FROM nba_api_budget ORDER BY started DESC LIMIT 1").fetchone()
    if error is not None:
        failures = min(8, failures+1)
        gap = max(gap, 86400 if status in (403,429) else 900*2**(failures-1))
        if retry:
            try:
                gap = max(gap, float(retry) if retry.isdigit() else parsedate_to_datetime(retry).timestamp()-now)
            except (TypeError, ValueError, OverflowError):
                pass
    else:
        failures = 0
    db.execute("UPDATE nba_api_budget SET resume=?, failures=? WHERE started=?", (now+gap, failures, started))
    db.commit()


def legacy_table(c, db, request):
    rid = request["request_id"]
    meta, = db.execute("SELECT * FROM nba_api_result_sets WHERE request_id=?", (rid,))
    headers = json.loads(meta["headers_json"])
    rows = [json.loads(r[0]) for r in db.execute(
        "SELECT payload_json FROM nba_api_raw_rows WHERE request_id=? ORDER BY row_number", (rid,))]
    if len(rows) != meta["row_count"] or len(rows) != request["row_count"] or not rows:
        raise ValueError("Incomplete archive")
    if request["endpoint_key"] == "defense_overall":
        if "CLOSE_DEF_PERSON_ID" not in headers or any(set(row)!=set(headers) for row in rows):
            raise ValueError("Invalid defense columns")
        if any(not c.ident(row.get("CLOSE_DEF_PERSON_ID")) for row in rows):
            raise ValueError("Missing defender")
        return dict(name=meta["dataset"], headers=headers, rowSet=rows)
    first, second = headers
    zones, columns = ast.literal_eval(first), ast.literal_eval(second)
    if not isinstance(zones,list) or not isinstance(columns,list) or not zones or len(set(zones))!=len(zones):
        raise ValueError("Invalid zones")
    offset = len(columns)-3*len(zones)
    if offset < 2 or columns[offset:] != ["FGM","FGA","FG_PCT"]*len(zones) or "Restricted Area" not in zones:
        raise ValueError("Unknown shot columns")
    keys = [first,second]+["column_"+str(i) for i in range(2,len(columns))]
    if any(set(row)!=set(keys) for row in rows):
        raise ValueError("Incomplete zone row")
    return dict(name=meta["dataset"],headers=[dict(columnNames=zones,columnsToSkip=offset,columnSpan=3),
                dict(columnNames=columns)],rowSet=[[row[k] for k in keys] for row in rows])


def normalize(params):
    result = {}
    for key, value in params.items():
        value = "" if value is None else str(value).lower()
        key = key.lower()
        if not value or (key in ("teamid","poround","period","month","opponentteamid","lastngames","oppteamid","playerid","twoway","activeroster") and value=="0"):
            continue
        if (key in ("rank","paceadjust","plusminus") and value=="n") or (key=="generalrange" and value=="overall"):
            continue
        result[key] = value
    return result


def recover(c, path, plans, version, static, start, report):
    specs = json.loads((c.DEFAULT_PLAN.parent/"nba_com_capture_plan_part1.json").read_bytes())["surfaces"]
    catalog = {p.key:p for p in plans if p.enabled}
    modules = {p.module:p for p in catalog.values()}
    run = "local_"+uuid.uuid4().hex
    changes, rejected = [], []
    from contextlib import closing
    with closing(c.connect(path)) as db:
        c.init_db(db)
        db.execute("""INSERT INTO nba_api_collection_runs(run_id,started_at,status,package_version,plan_version)
            VALUES(?,?,'running',?,?)""",(run,c.now_iso(),c.package_version(),version))
        db.commit()

        def save(plan,s,t,key,kw,payload,origin):
            rid = "req_"+uuid.uuid4().hex
            payload["local_origin"] = origin
            _, n, _ = c.archive_response(db,request_id=rid,run_id=run,plan=plan,season=s,
                season_type=t,variant_key=key,kwargs=kw,payload=payload,started_at=c.now_iso())
            changes.append(dict(scope=[s,t,plan.key,key],origin=origin,rows=n,request=rid))

        old = db.execute("""SELECT q.* FROM nba_api_requests q LEFT JOIN nba_api_responses a USING(request_id)
            WHERE a.request_id IS NULL AND q.status='success' AND q.season BETWEEN ? AND '2025-26'
            AND q.endpoint_key IN ('defense_overall','shot_locations','team_shot_locations','synergy_play_types')
            ORDER BY q.completed_at DESC""",(start,)).fetchall()
        for r in old:
            try:
                p = catalog[r["endpoint_key"]]
                s,t,k = r["season"],r["season_type"],r["variant_key"]
                v = next(v for v in p.variants if v["key"]==k)
                kw,_,errors = c.resolve_kwargs(c._endpoint_class(p),s,t,v,30)
                if errors or c.semantic(kw)!=c.semantic(json.loads(r["kwargs_json"])):
                    raise ValueError("Changed parameters")
                if c.cached(db,p,s,t,k,kw):
                    continue
                if r["row_count"]==0:
                    if db.execute("SELECT count(*) FROM nba_api_result_sets WHERE request_id=? AND row_count=0",
                                  (r["request_id"],)).fetchone()[0] == r["result_set_count"] > 0:
                        db.execute("UPDATE nba_api_requests SET status='empty' WHERE request_id=?", (r["request_id"],))
                        db.commit()
                        changes.append(dict(scope=[s,t,p.key,k],origin=r["request_id"],rows=0))
                    continue
                table = legacy_table(c,db,r)
                save(p,s,t,k,kw,dict(resultSets=[table]),r["request_id"])
            except (ValueError, KeyError, TypeError, SyntaxError, StopIteration, sqlite3.IntegrityError) as exc:
                db.rollback()
                rejected.append([r["request_id"],str(exc)])

        for spec in specs:
            p = modules.get(spec["endpoint"])
            if not p:
                continue
            cls = c._endpoint_class(p)
            for variant in spec["variants"]:
                root = static/"nba_com"/"surfaces"/spec["key"]/variant["key"]
                files = {(f.parent.name,f.stem):f for f in root.glob("*/*.json")}
                for directory in (c.ROOT/"raw/nba_com_stats", c.ROOT.parent/"raw/nba_com_stats"):
                    for f in (directory/spec["key"]/variant["key"]).glob("*/*/normalized.json"):
                        files.setdefault((f.parent.parent.name,f.parent.name),f)
                for (s,t),file in sorted(files.items()):
                    if not max(start,p.first_season)<=s<="2025-26" or t not in c.SEASON_TYPE_LABELS:
                        continue
                    try:
                        c.season_start(s)
                        expected = {**spec["params"],**variant["params"],spec["season_parameter"]:s,
                                    "SeasonType":c.SEASON_TYPE_LABELS[t]}
                        if p.key=="shot_locations":
                            expected.setdefault("LeagueID","00")
                        candidates = []
                        for v in p.variants:
                            kw,_,errors = c.resolve_kwargs(cls,s,t,v,30)
                            if not errors and normalize(c.wire_request(p,cls,kw)[1])==normalize(expected):
                                candidates.append((v["key"],kw))
                        if not candidates:
                            continue
                        (k,kw), = candidates
                        if c.cached(db,p,s,t,k,kw):
                            continue
                        raw = file.read_bytes()
                        obj = json.loads(raw)
                        if (obj["surface"],obj["variant"],obj["season"],obj["season_type"]) != (
                                spec["key"],variant["key"],s,c.SEASON_TYPE_LABELS[t]):
                            raise ValueError("Wrong capture scope")
                        params = obj["parameters"]
                        if not isinstance(params,dict) or not params:
                            raise ValueError("Missing capture parameters")
                        if any(normalize(expected).get(a)!=b and not (a in ("seasonyear","season") and b==s)
                               for a,b in normalize(params).items()):
                            raise ValueError("Unexpected capture filters")
                        table, = obj["tables"]
                        if table["name"]!=spec["result_set"]:
                            raise ValueError("Unexpected dataset")
                        if not table["rows"]:
                            continue
                        headers = table["headers"]
                        if len(set(headers))!=len(headers) or any(set(x)!=set(headers) for x in table["rows"]):
                            raise ValueError("Invalid table columns")
                        names = [h.replace("__","_") for h in headers]
                        data = dict(name=table["name"],headers=names,rowSet=[[x[h] for h in headers] for x in table["rows"]])
                        save(p,s,t,k,kw,dict(parameters=params,resultSets=[data]),hashlib.sha256(raw).hexdigest())
                    except (ValueError, KeyError, TypeError, OSError, sqlite3.IntegrityError) as exc:
                        db.rollback()
                        rejected.append([str(file),str(exc)])
        n = sum(x["rows"]>0 for x in changes)
        db.execute("""UPDATE nba_api_collection_runs SET completed_at=?,status=?,request_count=?,success_count=?
            WHERE run_id=?""",(c.now_iso(),"partial" if rejected else "success",n,n,run))
        db.commit()
    report.write_text(json.dumps(dict(changes=changes,rejected=rejected),indent=2))
    return dict(reused=n,empty=len(changes)-n,rejected=len(rejected))
