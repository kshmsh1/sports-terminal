import contextlib
import io
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from tools import collect_nba_api_modern_stats as c
from tools import phase4_modern_metrics as metrics
from tools.phase4_finish import import_snapshot
from tools.phase4_boxscore_review import digest, match_review
from tools.phase4_publish_modern import make_pairs, publish
from tools.phase4_modern_audit import verified_index

VERSION, PACKAGE, PLANS = c.load_plan(c.DEFAULT_PLAN)
PLAN = {p.key: p for p in PLANS}
SEASON = '2025-26'


def source(data, name="LeagueDashPlayerStats"):
    return {"resultSets": [{"name": name, "rowSet": data}]}


class Contracts(unittest.TestCase):
    def test_no_future_or_malformed_seasons(self):
        for x in ('2026-27', '2025-27', '2025-2026', '2024/25'):
            with self.assertRaises(ValueError):
                c.season_start(x)

    @unittest.skipUnless(c.package_version() == PACKAGE, "Requires pinned NBA environment")
    def test_wire_parameters_both_segments(self):
        expected = set()
        for t in ("regular", "playoffs"):
            plan = c.dry_run_plan(PLANS, set(), False, SEASON, t, 30)
            self.assertEqual(plan["errors"], 0)
            syn = next(x for x in plan["endpoints"] if x["endpoint_key"] == "synergy_play_types")
            self.assertEqual(len(syn["variants"]), 44)
            for row in syn["variants"]:
                kw = row["kwargs"]
                self.assertEqual(kw["season_type_all_star"], c.SEASON_TYPE_LABELS[t])
                expected.add((t, kw["player_or_team_abbreviation"], kw["type_grouping_nullable"], kw["play_type_nullable"]))
        self.assertEqual(len(expected), 88)

    def test_wire_parameter_equivalence_keeps_filters(self):
        from tools.phase4_cache import parameter_diff
        self.assertEqual(parameter_diff({"Season":"2025-26","LeagueID":"00","Month":0},
                                        {"SeasonYear":"2025-26","Month":0.0}),{})
        self.assertIn("month",parameter_diff({"Month":0},{"Month":1}))
        self.assertIn("permode",parameter_diff({"PerMode":"Totals"},{"PerMode":"PerGame"}))
        self.assertIn("leagueid",parameter_diff({"LeagueID":"00"},{"LeagueID":"10"}))

    def test_nested_headers_and_invalid_width(self):
        grouped = [{"columnNames":["Left","Right"],"columnsToSkip":1,"columnSpan":2},
                   {"columnNames":["ID","M","A","M","A"]}]
        _, rows = c._row_objects({"headers":grouped,"rowSet":[[1,2,3,4,5]]})
        self.assertEqual(rows[0]["Left_A"], 3)
        self.assertEqual(rows[0]["Right_A"], 5)
        for bad in ({"headers":grouped,"rowSet":[[1,2]]},
                    {"headers":["M","M"],"rowSet":[[2,4]]}, {"headers":["X"]}):
            with self.assertRaises(ValueError):
                c._row_objects(bad)

    def test_hustle_denominators_and_defensive_variants(self):
        self.assertEqual(metrics.values("hustle","default",dict(DEFLECTIONS=6,G=3,GP=8),{})["deflections_pg"], 2)
        self.assertNotIn("deflections_pg", metrics.values("hustle","default",dict(DEFLECTIONS=6,G=0),{}))
        values = metrics.values("defense_overall","three_pointers",dict(FG3M=2,FG3A=5,D_FGM=21),{})
        self.assertEqual(values, {"three_dfgm":2,"three_dfga":5,"three_dfg_pct":0.4})
        self.assertFalse(metrics.values("defense_overall","2_pointers",dict(D_FGA=10),{}))
        self.assertEqual(metrics.values("estimated_metrics","default",{"E_TOV_PCT":0.5},{})["tov_pct"],0.005)

    def test_zero_attempts_and_splits(self):
        self.assertNotIn("clutch_fg_pct",metrics.values("clutch","last_5_close",dict(GP=2,FGM=0,FGA=0),{}))
        self.assertFalse(metrics.values("synergy_play_types","isolation",dict(TYPE_GROUPING="Defensive",PLAY_TYPE="Isolation",PPP=1.2),{}))
        self.assertEqual(metrics.values("synergy_play_types","isolation",dict(TYPE_GROUPING="Offensive",PLAY_TYPE="Isolation",PPP=1.2),{}),{"isolation_ppp":1.2})
        self.assertEqual(metrics.values("tracking","passing",dict(POTENTIAL_AST=0,GP=2),{})["potential_apg"],0)

    def test_assisted_points_require_unique_integer_makes(self):
        base=dict(GP=2,FGM=7,FG3M=4,FGA=16,FTM=2,PTS=20)
        scoring=dict(GP=2,FGM=7,FGA=16,PCT_AST_2PM=.667,PCT_UAST_2PM=.333,PCT_AST_3PM=.75,PCT_UAST_3PM=.25)
        self.assertEqual(metrics.assisted_points(base,scoring),{"assisted_ppg":6.5,"unassisted_ppg":2.5})
        self.assertFalse(metrics.assisted_points(base,dict(scoring,PCT_AST_2PM=.5)))
        self.assertFalse(metrics.assisted_points(dict(base,PTS=21),scoring))
        self.assertFalse(metrics.assisted_points(dict(base,GP=3),scoring))

    def test_corner_total_not_counted_twice(self):
        d = {z+"_FGA":2 for z in ["Restricted Area","In The Paint (Non-RA)","Mid-Range","Left Corner 3",
                                   "Right Corner 3","Above the Break 3","Backcourt"]}
        d["Corner 3_FGA"]=4
        self.assertAlmostEqual(metrics.zone_values(d)["corner_three_frequency"],4/14)
        del d["Backcourt_FGA"]
        self.assertIsNone(metrics.zone_values(d)["rim_frequency"])

    def test_shot_samples_reconcile_and_are_not_partial(self):
        shot = {"player_id":"1","entity_id":"a","payload_json":json.dumps(dict(
            SHOT_MADE_FLAG=1,ACTION_TYPE="Reverse Dunk Shot",SHOT_ZONE_BASIC="Restricted Area"))}
        base = {"1":{"FGA":1,"FGM":1,"GP":2}}
        self.assertEqual(list(metrics.shot_metrics([shot],base))[0][1]["dunks_pg"],.5)
        self.assertFalse(list(metrics.shot_metrics([shot,shot],base)))
        base["1"]["FGA"]=4
        self.assertFalse(list(metrics.shot_metrics([shot],base)))

    def test_reconciled_shot_zones_and_heaves(self):
        d=dict(SHOT_MADE_FLAG=0,ACTION_TYPE="Jump Shot",SHOT_ZONE_BASIC="Backcourt",
               SHOT_ZONE_AREA="Back Court(BC)",MINUTES_REMAINING=0,SECONDS_REMAINING=1,SHOT_DISTANCE=45)
        row=dict(player_id="1",entity_id="shot",payload_json=json.dumps(d))
        base={"1":dict(FGM=0,FGA=1,GP=2)}
        values=list(metrics.shot_metrics([row],base))[0][1]
        self.assertEqual(values["heaves_pg"],.5)
        self.assertEqual(values["rim_fga"],0)
        self.assertNotIn("rim_fg_pct",values)
        d.pop("SHOT_DISTANCE")
        row["payload_json"]=json.dumps(d)
        self.assertNotIn("heaves_pg",list(metrics.shot_metrics([row],base))[0][1])

    def test_lineups_reconcile_before_rates(self):
        groups = {"7":{tuple("12345"):dict(TEAM_ABBREVIATION="AAA",MIN=18,PTS=20,PLUS_MINUS=3),
                       tuple("13456"):dict(TEAM_ABBREVIATION="AAA",MIN=18,PTS=18,PLUS_MINUS=-5)}}
        totals = {"7":dict(MIN=36,PTS=38,PLUS_MINUS=-2)}
        pairs, result = make_pairs(groups,totals)
        self.assertEqual(result["7"],"verified")
        row = next(r for r in pairs if (r["player_id"],r["teammate_id"])==("1","2"))
        self.assertEqual(row["without"]["plus_minus"], -10)
        self.assertEqual(row["with"]["pts"],40)
        totals["7"]["PTS"]=39
        self.assertFalse(make_pairs(groups,totals)[0][0]["with"])
        totals["7"]["MIN"]=48
        self.assertFalse(make_pairs(groups,totals)[0])
        groups["7"][("1","2")] = groups["7"][tuple("12345")]
        self.assertFalse(make_pairs(groups,totals)[0])

    def test_review_requires_identity_and_scoring(self):
        with tempfile.TemporaryDirectory() as root:
            path=Path(root)/"review.json"
            rows=[]; record=dict(season=SEASON,reconciled=True,sha256="digest")
            for i,side in enumerate(["home","away"]):
                points={str(n+1+5*i):1+i for n in range(5)}
                record[side]=dict(id=str(1+i),abbreviation=side,score=sum(points.values()),players=5,roster_points_sha256=digest(points))
                rows.extend(dict(TEAM_ID=1+i,TEAM_ABBREVIATION=side,PLAYER_ID=k,PTS=v) for k,v in points.items())
            path.write_text(json.dumps({"games":{"0022500147":record}}))
            self.assertEqual(match_review(SEASON,"regular","22500147",rows,path),("1","digest"))
            rows[0]["PTS"]+=1;rows[1]["PTS"]-=1
            self.assertIsNone(match_review(SEASON,"regular","22500147",rows,path))


@unittest.skipUnless(c.package_version() == PACKAGE, "Requires pinned NBA environment")
class Warehouse(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.path = self.root/"test.sqlite"
        self.db = c.connect(self.path)
        self.addCleanup(self.db.close)
        c.init_db(self.db)
        self.plan = PLAN["league_player_stats"]
        self.kw = c.resolve_kwargs(c._endpoint_class(self.plan),SEASON,"regular",self.plan.variants[0],20)[0]
        self.db.execute("INSERT INTO nba_api_collection_runs(run_id,started_at,status,package_version,plan_version) VALUES('a','b','running','1',3)")
        self.db.commit()

    def save(self, rid, payload, plan=None, key="base"):
        with self.db:
            c.archive_response(self.db,request_id=rid,run_id="a",plan=plan or self.plan,
                               season=SEASON,season_type="regular",variant_key=key,kwargs=self.kw,
                               payload=payload,started_at=c.now_iso())

    def test_failed_refresh_preserves_valid_archive_and_ignores_timeout(self):
        self.save("a",source([dict(PLAYER_ID=1,TEAM_ID=2,PTS=18,FGA=9)]))
        for bad in ({"other":[]},source([dict(PLAYER_NAME="unknown")]),
                    dict(source([dict(PLAYER_ID=1)]),parameters=dict(SeasonType="Playoffs"))):
            with self.assertRaises(ValueError):
                self.save("bad",bad)
        self.save("empty",source([]))
        self.assertEqual(c.cached(self.db,self.plan,SEASON,"regular","base",dict(self.kw,timeout=60)),"a")
        self.assertIsNone(c.cached(self.db,self.plan,SEASON,"regular","base",dict(self.kw,per_mode_detailed="PerGame")))
        self.assertEqual(self.db.execute("SELECT count(*) FROM nba_api_requests").fetchone()[0],2)
        with contextlib.redirect_stderr(io.StringIO()), patch.object(c, "fetch_payload", side_effect=ValueError("bad refresh")):
            result=c.collect(self.path,VERSION,[self.plan],[SEASON],["regular"],set(),False,0,0,60,True)
        self.assertTrue(result["failures"])
        c.materialize(self.path,plans=[self.plan])
        self.assertEqual(self.db.execute("SELECT metric_value FROM nba_api_metric_values WHERE metric_key='pps'").fetchone()[0],2)

    def test_authorized_provider_import_and_publication(self):
        from tools import phase4_provider_metrics as provider
        self.save("base",source([dict(PLAYER_ID=1,TEAM_ID=2,GP=10,PTS=18,FGA=9)]))
        c.materialize(self.path,plans=[self.plan])
        folder=self.root/"providers";folder.mkdir()
        file=folder/"example.json"
        obj=dict(provider="dunks-and-threes",season=SEASON,segment="regular",authorized=True,
                 basis="season_segment",source_url="https://dunksandthrees.com",version="test",
                 definition="Synthetic season EPM",rows=[dict(nba_id="1",gp=10,metric="epm",value=1.5)])
        file.write_text(json.dumps(obj))
        self.assertEqual(provider.ingest(c,self.db,folder)[0]["rows"],1)
        players={}
        sources=provider.augment(self.db,(SEASON,"regular"),{"1":{"GP":10}},players)
        self.assertEqual(players,{"1":{"epm":1.5}})
        self.assertEqual(sources["1"]["epm"]["provider"],"dunks-and-threes")
        obj["rows"][0]["gp"]=9;file.write_text(json.dumps(obj))
        self.assertIn("error",provider.ingest(c,self.db,folder)[0])
        self.assertEqual(self.db.execute("SELECT value FROM phase4_provider_metrics").fetchone()[0],1.5)
        self.assertFalse(provider.augment(self.db,(SEASON,"regular"),{"1":{"GP":9}},{}))
        self.assertFalse(provider.augment(self.db,(SEASON,"regular"),{"1":{"GP":10}},{"1":{"epm":9}}))

    def test_first_import_includes_same_year_combine_for_playoffs(self):
        combine = PLAN["combine"]
        with self.db:
            for plan, segment, payload in (
                (self.plan, "playoffs", source([dict(PLAYER_ID=1, TEAM_ID=2)])),
                (combine, "regular", source([dict(PLAYER_ID=1, SEASON=2025, WINGSPAN=81)], "DraftCombineStats")),
            ):
                v = plan.variants[0]
                kw = c.resolve_kwargs(c._endpoint_class(plan), SEASON, segment, v, 20)[0]
                c.archive_response(self.db, request_id=segment, run_id="a", plan=plan, season=SEASON,
                                   season_type=segment, variant_key=v["key"], kwargs=kw, payload=payload,
                                   started_at=c.now_iso())
        for _ in range(2):
            c.materialize(self.path, plans=[self.plan, combine])
            result = self.db.execute("""SELECT season_type,metric_value,request_id FROM nba_api_metric_values
                                          WHERE metric_key='wingspan'""").fetchall()
            self.assertEqual([tuple(r) for r in result], [("playoffs", 81, "regular")])

    def test_duplicate_events_archived_once_per_fact(self):
        item=dict(gameId="0022500001",playerId=1,teamId=3,period=1,eventNum=7,gameClockTime="1:00")
        self.save("d",dict(dunks=[item,item,dict(item,gameClockTime="1:01")]), PLAN["dunk_tracking"],"default")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM nba_api_raw_rows").fetchone()[0],3)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM nba_api_fact_keys").fetchone()[0],2)
        with self.assertRaisesRegex(ValueError,"Conflicting fact identity"):
            self.save("e",dict(dunks=[item,dict(item,dunkScore=9)]),PLAN["dunk_tracking"],"default")

    def test_identical_season_rows_and_conflicting_observations(self):
        row = dict(PLAYER_ID=1, TEAM_ID=2, GP=10, PTS=18, FGA=9)
        self.save("dup",source([row,row]))
        self.assertEqual(self.db.execute("SELECT count(*) FROM nba_api_raw_rows").fetchone()[0],2)
        self.assertEqual(self.db.execute("SELECT count(*) FROM nba_api_fact_keys").fetchone()[0],1)
        with self.assertRaisesRegex(ValueError,"differing fields.*PTS"):
            self.save("bad",source([row,dict(row,PTS=19)]))
        self.assertEqual(self.db.execute("SELECT count(*) FROM nba_api_requests").fetchone()[0],1)

    def test_newest_success_and_content_addressed_publication(self):
        for rid,points in (("z",24),("a",18)):
            self.save(rid,source([dict(PLAYER_ID=1,TEAM_ID=2,PTS=points,FGA=9)]))
        for _ in range(2):
            c.materialize(self.path,plans=[self.plan])
            publish(self.db,self.root,(SEASON,"regular"))
        path=self.root/"modern"/SEASON/"regular"/"index.json"
        obj=json.loads(path.read_bytes())
        self.assertEqual(obj["players"]["1"]["pps"],2)
        self.assertEqual(verified_index(path, SEASON, "regular")["players"],1)
        (path.parent/obj["tables"][0]["path"]).write_text("[]")
        with self.assertRaises(ValueError):
            verified_index(path,SEASON,"regular")

    def test_checked_snapshot_idempotent(self):
        p=self.root/"snapshot.zip";m=self.root/"meta.json"
        record=json.dumps([c.now_iso(),SEASON,"regular",self.plan.key,"base",self.kw,source([dict(PLAYER_ID=1,TEAM_ID=2)])]).encode()
        with zipfile.ZipFile(p,"w") as z:
            z.writestr("a.json",record)
        m.write_text(json.dumps(dict(responses=1,content_sha256=hashlib.sha256(b"a.json"+hashlib.sha256(record).digest()).hexdigest())))
        self.assertEqual(import_snapshot(p,self.path,PLANS,VERSION,m)["populated"],1)
        self.assertEqual(import_snapshot(p,self.path,PLANS,VERSION,m)["skipped"],1)
        with zipfile.ZipFile(p,"w") as z:
            z.writestr("a.json",b"[]")
        with self.assertRaises(ValueError):
            import_snapshot(p,self.path,PLANS,VERSION,m)
