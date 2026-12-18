import unittest
from tools.phase4_event_metrics import game_counts


class EventMetricsTest(unittest.TestCase):
    def test_reconciles_made_shots_assists_and_game_scope(self):
        events=[]
        def event(period,clock,kind,**kw):
            events.append(dict(eventnum=len(events)+1,period=period,pctimestring=clock,eventmsgtype=kind,**kw))
        for period in range(1,5):
            event(period,"12:00",12)
            if period==1:
                event(period,"11:00",1,player1_id=1,player1_team_id=100,
                      player2_id=2,player2_team_id=100,score="0 - 2")
                event(period,"10:00",1,player1_id=3,player1_team_id=200,score="3 - 2")
            event(period,"00:00",13)
        game=dict(home_score=2,away_score=3,home_nba_id="100",away_nba_id="200")
        logs={
            "1":dict(TEAM_ID=100,FGM=1,FGA=1,FG3M=0,AST=0),
            "2":dict(TEAM_ID=100,FGM=0,FGA=0,FG3M=0,AST=1),
            "3":dict(TEAM_ID=200,FGM=1,FGA=1,FG3M=1,AST=0)}
        counts=game_counts(events,game,logs)
        self.assertEqual(counts["1"]["assisted"],2)
        self.assertEqual(counts["3"]["unassisted"],3)
        self.assertIsNone(game_counts(events[:-1],game,logs))
        self.assertIsNone(game_counts(events,dict(game,away_score=4),logs))
        logs["2"]["AST"]=0
        self.assertIsNone(game_counts(events,game,logs))
