import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tools import collect_nba_api_modern_stats as c
from tools import phase4_cache as cache


class BudgetTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)

    def test_concurrent_attempt_and_retry_after(self):
        with patch.object(cache.time,"time",return_value=100):
            self.assertEqual(cache.reserve(self.db,0),0)
            self.assertGreater(cache.reserve(self.db,0),0)
            error = RuntimeError()
            error.response = SimpleNamespace(status_code=429,headers={"Retry-After":"100000"})
            cache.finish_attempt(self.db,0,error)
            self.assertEqual(cache.reserve(self.db,0),100000)

    def test_spacing_without_daily_or_rolling_limits(self):
        for i in range(100):
            with patch.object(cache.time,"time",return_value=100+i*6):
                self.assertEqual(cache.reserve(self.db,0),0)
                cache.finish_attempt(self.db,0)
                self.assertEqual(cache.reserve(self.db,0),6)

    def test_failure_does_not_create_cooldown(self):
        with patch.object(cache.time,"time",return_value=100):
            self.assertEqual(cache.reserve(self.db,0),0)
            cache.finish_attempt(self.db,0,TimeoutError())
            self.assertEqual(cache.reserve(self.db,0),6)
        with patch.object(cache.time,"time",return_value=106):
            self.assertEqual(cache.reserve(self.db,0),0)
            self.assertEqual(cache.reserve(self.db,10),10)


version, package, plans = c.load_plan(c.DEFAULT_PLAN)


@unittest.skipUnless(c.package_version()==package, "Requires pinned NBA environment")
class LocalTests(unittest.TestCase):
    def test_reuse_defender_and_reject_filtered_data(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            folder = root/"nba_com/surfaces/players_defense_dashboard/overall/2025-26"
            folder.mkdir(parents=True)
            file = folder/"regular.json"
            row = dict(CLOSE_DEF_PERSON_ID=123, PLAYER_LAST_TEAM_ID=1,D_FGM=3,D_FGA=8)
            params = dict(Season="2025-26", SeasonType="Regular Season",DefenseCategory="Overall",Month=1)
            obj = dict(surface="players_defense_dashboard",variant="overall",season="2025-26",
                       season_type="Regular Season",parameters=params,
                       tables=[dict(name="LeagueDashPTDefend",headers=list(row),rows=[row])])
            def run():
                file.write_text(json.dumps(obj))
                with patch.object(c,"ROOT",root):
                    return cache.recover(c,root/"db",plans,version,root,"2025-26",root/"log")
            self.assertEqual(run()["rejected"],1)
            raw = root/"raw/nba_com_stats/players_defense_dashboard/overall/2025-26/regular/normalized.json"
            raw.parent.mkdir(parents=True)
            raw.write_text(json.dumps(dict(obj,parameters=dict(params,Month=0))))
            with patch.object(c,"ROOT",root):
                result=run()
                self.assertEqual(result["reused"],1)
                self.assertEqual(result["rejected_by_reason"],{"Unexpected capture filters":1})
            raw.unlink()
            params["Month"]=0
            self.assertEqual(run()["reused"],0)
            with c.connect(root/"db") as db:
                db.execute("DELETE FROM nba_api_fact_keys")
                db.execute("DELETE FROM nba_api_responses")
                db.execute("UPDATE nba_api_raw_rows SET player_id=''")
            file.unlink()
            with patch.object(c,"ROOT",root):
                self.assertEqual(cache.recover(c,root/"db",plans,version,root,"2025-26",root/"log")["reused"],1)
            c.materialize(root/"db",plans=plans)
            self.assertEqual(db.execute("SELECT metric_value FROM nba_api_metric_values WHERE metric_key='dfg_pct'").fetchone()[0],.375)
            db.close()
