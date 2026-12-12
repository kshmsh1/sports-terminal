"""Review disputed final scores using NBA Stats Traditional V3 box scores.

Only compact verification evidence belongs in git. Retain any source disagreement.
"""
import argparse
import hashlib
import json
from pathlib import Path
import time

ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / "docs/data/phase4_official_boxscore_review.json"
MODERN = {
    "2024-25": ("0022400147", "0022400621", "0022400633", "0022401229", "0022401230"),
    "2025-26": ("0022500147", "0022500578", "0022500602", "0022501229", "0022501230"),
}


def digest(points):
    return hashlib.sha256(json.dumps(sorted(points.items()), separators=(",", ":")).encode()).hexdigest()


def evidence(raw, gid, season):
    game = json.loads(raw)["boxScoreTraditional"]
    if game["gameId"] != gid or game["homeTeamId"] == game["awayTeamId"]:
        raise ValueError("Game identity mismatch")
    record = dict(season=season, sha256=hashlib.sha256(raw).hexdigest())
    for side in ("home", "away"):
        team = game[side + "Team"]
        if team["teamId"] != game[side + "TeamId"]:
            raise ValueError("Wrong team")
        players = [p for p in team["players"] if p["statistics"]["minutes"] or p["statistics"]["points"]]
        points = {str(p["personId"]): p["statistics"]["points"] for p in players}
        if len(points) != len(players) or len(points) < 5 or not all(isinstance(x, int) and x >= 0 for x in points.values()):
            raise ValueError("Invalid roster")
        record[side] = dict(id=str(team["teamId"]), abbreviation=team["teamTricode"],
                            score=team["statistics"]["points"], player_points=sum(points.values()),
                            players=len(points), roster_points_sha256=digest(points))
    record["reconciled"] = (record["home"]["score"] != record["away"]["score"] and
                            all(record[s]["score"] == record[s]["player_points"] for s in ("home", "away")))
    return record


def match_review(season, segment, game_id, rows, report=REPORT):
    gid = game_id.zfill(10)
    if segment != "regular" or gid not in MODERN.get(season, ()) or not report.is_file():
        return None
    item = json.loads(report.read_bytes())["games"].get(gid)
    if not item or item["season"] != season or not item["reconciled"]:
        return None
    for side in ("home", "away"):
        t = item[side]
        roster = {}
        for row in rows:
            if str(row.get("TEAM_ID")).removesuffix(".0") != t["id"]:
                continue
            pid = str(row.get("PLAYER_ID")).removesuffix(".0")
            if pid in roster or str(row.get("TEAM_ABBREVIATION")) != t["abbreviation"]:
                return None
            try:
                points = float(row["PTS"])
            except (TypeError, KeyError, ValueError):
                return None
            if not points.is_integer() or points < 0:
                return None
            roster[pid] = int(points)
        if (len(roster) != t["players"] or sum(roster.values()) != t["score"]
                or digest(roster) != t["roster_points_sha256"]):
            return None
    if len(rows) != item["home"]["players"] + item["away"]["players"]:
        return None
    return item["home"]["id"], item["sha256"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, help="Directory with game ID JSON files")
    parser.add_argument("--out", type=Path, default=REPORT)
    args = parser.parse_args()
    historical = json.loads((ROOT / "docs/data/phase4a_historical_scoring_discrepancies_2026_11_26.json").read_bytes())
    games = {gid: season for season, group in MODERN.items() for gid in group}
    for g in historical["games"]:
        year = int(g["date"][:4]) - int(int(g["date"][5:7]) < 7)
        games[g["game_id"]] = f"{year}-{(year + 1) % 100:02d}"
    result = {"endpoint": "https://stats.nba.com/stats/boxscoretraditionalv3",
              "parameters": {"EndPeriod": 0, "EndRange": 0, "RangeType": 0, "StartPeriod": 0, "StartRange": 0},
              "games": {}}
    for gid, season in games.items():
        if args.source:
            raw = (args.source / (gid + ".json")).read_bytes()
        else:
            import requests
            from nba_api.stats.library.http import STATS_HEADERS
            time.sleep(3)
            r = requests.get(result["endpoint"], params=sorted(dict(result["parameters"], GameID=gid).items()),
                             headers=STATS_HEADERS, timeout=40)
            r.raise_for_status()
            raw = r.content
        result["games"][gid] = evidence(raw, gid, season)
    args.out.write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
