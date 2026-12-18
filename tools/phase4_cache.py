"""Replay verified local captures and persist live collection limits."""
import ast
import hashlib
import json
import collections
import contextlib
import fcntl
import sqlite3
import time
import uuid
from email.utils import parsedate_to_datetime


@contextlib.contextmanager
def collection_lock(path):
    """Serialize collectors sharing a warehouse; release automatically on exit/crash."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(str(path.resolve()) + ".collection.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def reserve(db, delay):
    """Persist only minimum start spacing and explicit server Retry-After."""
    db.execute("""CREATE TABLE IF NOT EXISTS nba_api_request_spacing
        (id INTEGER PRIMARY KEY CHECK(id=1), started REAL NOT NULL, retry_until REAL NOT NULL)""")
    db.execute("BEGIN IMMEDIATE")
    now = time.time()
    last = db.execute("SELECT started,retry_until FROM nba_api_request_spacing WHERE id=1").fetchone()
    wait = max(0, max(last[0]+max(6,delay),last[1])-now) if last else 0
    if wait:
        db.rollback()
        return wait
    db.execute("INSERT OR REPLACE INTO nba_api_request_spacing VALUES (1,?,0)",(now,))
    db.commit()
    return 0


def finish_attempt(db, delay, error=None):
    response = getattr(error, "response", None)
    retry = getattr(response, "headers", {}).get("Retry-After", "")
    if not retry:
        return
    now = time.time()
    try:
        until = now+float(retry) if retry.isdigit() else parsedate_to_datetime(retry).timestamp()
    except (TypeError, ValueError, OverflowError):
        return
    db.execute("UPDATE nba_api_request_spacing SET retry_until=? WHERE id=1",(max(now,until),))
    db.commit()


def legacy_table(c, db, request):
    rid = request["request_id"]
    meta, = db.execute("SELECT * FROM nba_api_result_sets WHERE request_id=?", (rid,))
    headers = json.loads(meta["headers_json"])
    rows = [json.loads(r[0]) for r in db.execute(
        "SELECT payload_json FROM nba_api_raw_rows WHERE request_id=? ORDER BY row_number", (rid,))]
    if len(rows) != meta["row_count"] or len(rows) != request["row_count"] or not rows:
        raise ValueError("Incomplete archive")
    ep = request["endpoint_key"]
    if ep == "synergy_play_types":
        if not {"PLAYER_ID","PLAY_TYPE","TYPE_GROUPING","PPP"}.issubset(headers) and not {"TEAM_ID","PLAY_TYPE","TYPE_GROUPING","PPP"}.issubset(headers):
            raise ValueError("Invalid Synergy columns")
        if any(set(row)!=set(headers) for row in rows):
            raise ValueError("Incomplete Synergy rows")
        return dict(name=meta["dataset"], headers=headers, rowSet=rows)
    if ep == "defense_overall":
        if "CLOSE_DEF_PERSON_ID" not in headers or any(set(row)!=set(headers) for row in rows):
            raise ValueError("Invalid defense columns")
        if any(not c.ident(row.get("CLOSE_DEF_PERSON_ID")) for row in rows):
            raise ValueError("Missing defender")
        return dict(name=meta["dataset"], headers=headers, rowSet=rows)
    zone = "Restricted Area_OPP_FGA" if request["variant_key"]=="opponent" else "Restricted Area_FGA"
    if zone in headers:
        if any(set(row)!=set(headers) for row in rows):
            raise ValueError("Incomplete flattened zone rows")
        return dict(name=meta["dataset"],headers=headers,rowSet=rows)
    first, second = headers
    zones, columns = ast.literal_eval(first), ast.literal_eval(second)
    if not isinstance(zones,list) or not isinstance(columns,list) or not zones or len(set(zones))!=len(zones):
        raise ValueError("Invalid zones")
    offset = len(columns)-3*len(zones)
    if offset < 2 or columns[offset:] not in (["FGM","FGA","FG_PCT"]*len(zones), ["OPP_FGM","OPP_FGA","OPP_FG_PCT"]*len(zones)) or "Restricted Area" not in zones:
        raise ValueError("Unknown shot columns")
    keys = [first,second]+["column_"+str(i) for i in range(2,len(columns))]
    if any(set(row)!=set(keys) for row in rows):
        raise ValueError("Incomplete zone row")
    return dict(name=meta["dataset"],headers=[dict(columnNames=zones,columnsToSkip=offset,columnSpan=3),
                dict(columnNames=columns)],rowSet=[[row[k] for k in keys] for row in rows])


def normalize(params):
    result = {}
    for key, value in params.items():
        value = "" if value is None else str(int(value)) if type(value) is float and value.is_integer() else str(value).strip().lower()
        key = key.lower()
        if key == "seasonyear":
            key = "season"
        if key == "leagueid" and value == "00":
            continue  # All configured stats endpoints target the NBA league.
        if not value or (key in ("teamid","poround","period","month","opponentteamid","lastngames","oppteamid","playerid","twoway","activeroster") and value=="0"):
            continue
        if (key in ("rank","paceadjust","plusminus") and value=="n") or (key=="generalrange" and value=="overall"):
            continue
        if key in result and result[key] != value:
            raise ValueError("Conflicting parameter aliases: " + key)
        result[key] = value
    return result


def parameter_diff(expected, actual):
    a, b = normalize(expected), normalize(actual)
    return {k: {"expected": a.get(k), "actual": b.get(k)}
            for k in sorted(a.keys() | b.keys()) if a.get(k) != b.get(k)}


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
                old_kw = json.loads(r["kwargs_json"])
                if errors:
                    raise ValueError("Changed parameters: " + repr(errors))
                if c.semantic(kw) != c.semantic(old_kw):
                    try:
                        old_wire = c.wire_request(p, c._endpoint_class(p), old_kw)
                        new_wire = c.wire_request(p, c._endpoint_class(p), kw)
                        diff = parameter_diff(new_wire[1], old_wire[1])
                        if old_wire[0] != new_wire[0] or diff:
                            raise ValueError("Changed parameters: " + repr(diff))
                    except TypeError as exc:
                        raise ValueError("Changed parameters: " + str(exc)) from exc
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
                files = collections.defaultdict(list)
                for f in root.glob("*/*.json"):
                    files[f.parent.name,f.stem].append(f)
                for directory in (c.ROOT/"raw/nba_com_stats", c.ROOT.parent/"raw/nba_com_stats"):
                    for f in (directory/spec["key"]/variant["key"]).glob("*/*/normalized.json"):
                        files[f.parent.parent.name,f.parent.name].append(f)
                for (s,t),candidates_files in sorted(files.items()):
                    for file in candidates_files:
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
                                break
                            raw = file.read_bytes()
                            obj = json.loads(raw)
                            if (obj["surface"],obj["variant"],obj["season"],obj["season_type"]) != (
                                    spec["key"],variant["key"],s,c.SEASON_TYPE_LABELS[t]):
                                raise ValueError("Wrong capture scope")
                            params = obj["parameters"]
                            if not isinstance(params,dict) or not params:
                                raise ValueError("Missing capture parameters")
                            expected_normalized = normalize(expected)
                            unexpected = {a: {"actual": b, "expected": expected_normalized.get(a)}
                                          for a,b in normalize(params).items()
                                          if expected_normalized.get(a) != b}
                            if unexpected:
                                raise ValueError("Unexpected capture filters: " + repr(unexpected))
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
                            break
                        except (ValueError, KeyError, TypeError, OSError, sqlite3.IntegrityError) as exc:
                            db.rollback()
                            rejected.append([str(file),str(exc)])
        n = sum(x["rows"]>0 for x in changes)
        db.execute("""UPDATE nba_api_collection_runs SET completed_at=?,status=?,request_count=?,success_count=?
            WHERE run_id=?""",(c.now_iso(),"partial" if rejected else "success",n,n,run))
        db.commit()
    reasons = dict(collections.Counter(reason.split(":",1)[0] for _,reason in rejected))
    report.parent.mkdir(parents=True,exist_ok=True)
    report.write_text(json.dumps(dict(changes=changes,rejected=rejected,rejected_by_reason=reasons),indent=2))
    return dict(reused=n,empty=len(changes)-n,rejected=len(rejected),rejected_by_reason=reasons)
