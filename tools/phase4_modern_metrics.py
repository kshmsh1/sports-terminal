"""Explicit NBA stat mappings. All count sources in plan v3 request Totals."""
import collections
import json
import math


def number(x):
    if isinstance(x, bool):
        return None
    try:
        value = float(x)
    except (ValueError, TypeError):
        return None
    return value if math.isfinite(value) else None


def ratio(a, b):
    a, b = number(a), number(b)
    return a / b if a is not None and b is not None and b > 0 else None


def difference(a, b):
    a, b = number(a), number(b)
    return a - b if a is not None and b is not None and a >= b >= 0 else None


def zone_values(d):
    # "Corner 3" repeats the left and right corner columns. Never count it twice.
    fields = ["Restricted Area", "In The Paint (Non-RA)", "Mid-Range",
              "Left Corner 3", "Right Corner 3", "Above the Break 3", "Backcourt"]

    def total(indexes, stat):
        values = [number(d.get(fields[i] + "_" + stat)) for i in indexes]
        return sum(values) if None not in values else None

    attempts = total(range(7), "FGA")
    out = {}
    for prefix, indexes in (("rim", [0]), ("paint", [0, 1]), ("midrange", [2]),
                            ("left_corner_three", [3]), ("right_corner_three", [4]),
                            ("corner_three", [3, 4])):
        fgm, fga = total(indexes, "FGM"), total(indexes, "FGA")
        out[prefix + "_frequency"] = ratio(fga, attempts)
        out[prefix + ("_pct" if prefix.endswith("three") else "_fg_pct")] = ratio(fgm, fga)
        if prefix in ("rim", "midrange"):
            out[prefix + "_fgm"], out[prefix + "_fga"] = fgm, fga
    return out


def values(ep, variant, d, base):
    """Map only the exact requested split. Missing inputs and zero attempts stay null."""
    out = {}

    def direct(**pairs):
        for key, field in pairs.items():
            out[key] = number(d.get(field))

    def per_game(games="GP", **pairs):
        for key, field in pairs.items():
            out[key] = ratio(d.get(field), d.get(games))

    if ep in ("league_player_stats", "league_team_stats"):
        if variant == "advanced":
            direct(ortg="OFF_RATING", drtg="DEF_RATING", net_rating="NET_RATING", pace="PACE",
                   ast_pct="AST_PCT", ast_to="AST_TO", trb_pct="REB_PCT", drb_pct="DREB_PCT",
                   orb_pct="OREB_PCT", pie="PIE", usage="USG_PCT", ts_pct="TS_PCT", efg_pct="EFG_PCT")
        elif variant == "scoring":
            direct(assisted_fg_pct="PCT_AST_FGM", unassisted_fg_pct="PCT_UAST_FGM")
        elif variant == "base":
            direct(age="AGE", personal_fouls="PF")
            for k, field in (("pps", "PTS"), ("three_par", "FG3A"), ("three_frequency", "FG3A"), ("ftr", "FTA")):
                out[k] = ratio(d.get(field), d.get("FGA"))
            out["two_pct"] = ratio(difference(d.get("FGM"), d.get("FG3M")), difference(d.get("FGA"), d.get("FG3A")))
    elif ep == "player_bio_stats":
        direct(height="PLAYER_HEIGHT_INCHES", weight="PLAYER_WEIGHT", draft_year="DRAFT_YEAR",
               draft_round="DRAFT_ROUND", draft_number="DRAFT_NUMBER")
    elif ep == "estimated_metrics":
        out["tov_pct"] = ratio(d.get("E_TOV_PCT"), 100)
    elif ep in ("hustle", "team_hustle"):
        direct(hustle_gp="G", hustle_minutes="MIN", loose_ball_off_pct="PCT_LOOSE_BALLS_RECOVERED_OFF",
               loose_ball_def_pct="PCT_LOOSE_BALLS_RECOVERED_DEF", off_box_out_pct="PCT_BOX_OUTS_OFF",
               def_box_out_pct="PCT_BOX_OUTS_DEF", box_out_team_reb_pct="PCT_BOX_OUTS_TEAM_REB",
               box_out_pct="PCT_BOX_OUTS_REB")
        per_game("G", hustle_mpg="MIN", deflections_pg="DEFLECTIONS", charges_drawn_pg="CHARGES_DRAWN",
                 contested_shots_pg="CONTESTED_SHOTS", contested_twos_pg="CONTESTED_SHOTS_2PT",
                 contested_threes_pg="CONTESTED_SHOTS_3PT", screen_apg="SCREEN_ASSISTS",
                 screen_assist_points_pg="SCREEN_AST_PTS", loose_balls_recovered_pg="LOOSE_BALLS_RECOVERED",
                 off_loose_balls_recovered_pg="OFF_LOOSE_BALLS_RECOVERED",
                 def_loose_balls_recovered_pg="DEF_LOOSE_BALLS_RECOVERED", off_box_outs_pg="OFF_BOXOUTS",
                 def_box_outs_pg="DEF_BOXOUTS", box_out_team_rebounds_pg="BOX_OUT_PLAYER_TEAM_REBS",
                 box_out_player_rebounds_pg="BOX_OUT_PLAYER_REBS", box_outs_pg="BOX_OUTS")
    elif ep in ("defense_overall", "team_defense"):
        prefix = {"overall": "", "less_than_6ft": "rim_", "three_pointers": "three_"}.get(variant)
        if prefix is not None:
            made, attempted = {"overall": ("D_FGM", "D_FGA"), "less_than_6ft": ("FGM_LT_06", "FGA_LT_06"),
                               "three_pointers": ("FG3M", "FG3A")}[variant]
            out[prefix + "dfgm"] = number(d.get(made))
            out[prefix + "dfga"] = number(d.get(attempted))
            out[prefix + "dfg_pct"] = ratio(d.get(made), d.get(attempted))
    elif ep in ("clutch", "team_clutch"):
        if variant == "last_5_close":
            per_game(clutch_mpg="MIN", clutch_ppg="PTS", clutch_rpg="REB", clutch_apg="AST",
                     clutch_spg="STL", clutch_bpg="BLK", clutch_tpg="TOV", clutch_pf_pg="PF")
            for key, src in (("fg", "FG"), ("three", "FG3"), ("ft", "FT")):
                made, attempts = d.get(src+"M"), d.get(src+"A")
                name = "clutch_" + key
                out[name + "_pct"] = ratio(made, attempts)
                suffix = "_p" if key == "three" else ""
                out[name + suffix + "m"], out[name + suffix + "a"] = number(made), number(attempts)
        elif variant == "last_5_close_advanced":
            direct(clutch_net_rating="NET_RATING")
    elif ep == "tracking":
        v = variant.removeprefix("team_")
        if v == "passing":
            per_game(passes_pg="PASSES_MADE", secondary_apg="SECONDARY_AST", potential_apg="POTENTIAL_AST", ft_apg="FT_AST")
        elif v == "possessions":
            per_game(touches_pg="TOUCHES")
            direct(time_per_touch="AVG_SEC_PER_TOUCH", dribbles_per_touch="AVG_DRIB_PER_TOUCH")
        elif v == "speed_distance":
            direct(average_speed="AVG_SPEED", distance_traveled="DIST_MILES")
        elif v == "drives":
            per_game(drive_ppg="DRIVE_PTS", drive_apg="DRIVE_AST")
        elif v == "rebounding":
            per_game(contested_rpg="REB_CONTEST", contested_dreb_pg="DREB_CONTEST",
                     contested_orb_pg="OREB_CONTEST", deferred_rebounds_pg="REB_CHANCE_DEFER")
            for prefix, stat in (("uncontested_rpg", "REB"), ("uncontested_dreb_pg", "DREB"), ("uncontested_orb_pg", "OREB")):
                out[prefix] = ratio(d.get(stat + "_UNCONTEST"), d.get("GP"))
        elif v in ("catch_shoot", "pull_up"):
            field = "CATCH_SHOOT_FG3" if v == "catch_shoot" else "PULL_UP_FG3"
            out[v + "_three_pct"] = ratio(d.get(field+"M"), d.get(field+"A"))
            if d.get("GP") and d.get("GP") == base.get("GP"):
                out[v + "_three_frequency"] = ratio(d.get(field+"A"), base.get("FGA"))
    elif ep == "synergy_play_types":
        if d.get("TYPE_GROUPING", "").lower() == "offensive":
            key = {"isolation": "isolation", "transition": "transition", "prballhandler": "pnr_ball_handler",
                   "prrollman": "pnr_roll_man", "postup": "post_up", "spotup": "spot_up"}.get(d["PLAY_TYPE"].lower())
            if key:
                out[key + "_ppp"] = number(d.get("PPP"))
                if key == "transition":
                    direct(transition_offense_ppp="PPP")
        elif d.get("PLAY_TYPE", "").lower() == "transition":
            direct(transition_defense_ppp="PPP")
    elif ep in ("shot_locations", "team_shot_locations") and variant == "default":
        out.update(zone_values(d))
    elif ep == "gravity":
        direct(offensive_gravity="AVGGRAVITYSCORE")
    return {k: x for k, x in out.items() if x is not None and math.isfinite(x)}


def shot_metrics(rows, bases):
    """Use only reconciled full player samples and the NBA's explicit court zones."""
    totals, source = collections.defaultdict(collections.Counter), {}
    seen = set()
    bad = set()
    zone_bad = set()
    clock_bad = set()
    for row in rows:
        player = row["player_id"]
        if row["entity_id"] in seen:
            bad.add(player)
        seen.add(row["entity_id"])
        source[player] = row
        d = json.loads(row["payload_json"])
        counts = totals[player]
        counts["FGA"] += 1
        counts["FGM"] += d["SHOT_MADE_FLAG"]
        zone = d.get("SHOT_ZONE_BASIC")
        if zone not in ("Restricted Area","In The Paint (Non-RA)","Mid-Range","Left Corner 3",
                        "Right Corner 3","Above the Break 3","Backcourt"):
            zone_bad.add(player)
        else:
            counts[zone+"_FGA"] += 1
            counts[zone+"_FGM"] += d["SHOT_MADE_FLAG"]
        # Explicit conservative heave definition using the recorded whole-second clock.
        m, sec, dist = (number(d.get(k)) for k in ("MINUTES_REMAINING","SECONDS_REMAINING","SHOT_DISTANCE"))
        if None in (m,sec,dist) or not (0<=m and 0<=sec<60 and 0<=dist):
            clock_bad.add(player)
        elif m==0 and sec<=1 and dist>=40:
            counts["heaves"] += 1
        action = d["ACTION_TYPE"].lower()
        for kind in ("dunk", "layup"):
            if kind in action:
                counts[kind] += 1
                counts[kind + "_made"] += d["SHOT_MADE_FLAG"]
        if d["SHOT_ZONE_BASIC"] == "Above the Break 3":
            area = {"Right Side Center(RC)": "right_wing", "Left Side Center(LC)": "left_wing",
                    "Center(C)": "middle"}.get(d["SHOT_ZONE_AREA"])
            if area:
                counts[area] += 1
                counts[area + "_made"] += d["SHOT_MADE_FLAG"]
    for pid, counts in totals.items():
        base = bases.get(pid, {})
        if pid in bad or not all(counts[x] == base.get(x) for x in ("FGM", "FGA")):
            continue
        out = {}
        if pid not in zone_bad:
            out.update(zone_values({zone+"_"+stat:counts[zone+"_"+stat]
                for zone in ("Restricted Area","In The Paint (Non-RA)","Mid-Range","Left Corner 3",
                             "Right Corner 3","Above the Break 3","Backcourt") for stat in ("FGA","FGM")}))
        if pid not in clock_bad:
            out["heaves_pg"] = ratio(counts["heaves"],base.get("GP"))
        for kind in ("dunk", "layup"):
            out[kind + "s_pg"] = ratio(counts[kind], base["GP"])
            out[kind + "_fg_pct"] = ratio(counts[kind + "_made"], counts[kind])
        for suffix in ("", "_made"):
            counts["wing" + suffix] = counts["left_wing" + suffix] + counts["right_wing" + suffix]
        for area in ("right_wing", "left_wing", "middle", "wing"):
            out[area + "_three_frequency"] = ratio(counts[area], counts["FGA"])
            out[area + "_three_pct"] = ratio(counts[area + "_made"], counts[area])
        yield source[pid], {k: v for k, v in out.items() if v is not None}

def related_metrics(db, scope, bases):
    sides = collections.defaultdict(dict)
    for r in db.execute("""SELECT * FROM nba_api_facts WHERE season=? AND season_type=?
                           AND grain='on_off'""", scope):
        d = json.loads(r["payload_json"])
        if (number(d.get("MIN")) or 0) > 0 and number(d.get("NET_RATING")) is not None:
            sides[r["player_id"], r["team_id"]][d["COURT_STATUS"]] = (r, float(d["NET_RATING"]))
    for pair in sides.values():
        if "On" in pair and "Off" in pair:
            yield pair["On"][0], {"on_off": pair["On"][1] - pair["Off"][1]}

    # Use the most recent recorded combine, with the original annual request ID.
    seen = set()
    for row in db.execute("""SELECT * FROM nba_api_facts WHERE grain='combine' AND season<=?
                             ORDER BY season DESC""", (scope[0],)):
        pid = row["player_id"]
        if pid not in bases or pid in seen:
            continue
        seen.add(pid)
        raw = json.loads(row["payload_json"])
        fields = {"wingspan": "WINGSPAN", "standing_reach": "STANDING_REACH", "hand_width": "HAND_WIDTH",
                  "hand_length": "HAND_LENGTH", "standing_jump": "STANDING_VERTICAL_LEAP",
                  "max_vertical_jump": "MAX_VERTICAL_LEAP"}
        yield row, {key: number(raw.get(field)) for key, field in fields.items()
                    if (number(raw.get(field)) or 0) > 0}


def assisted_points(base, scoring):
    """Accept rounded shares only if there is a single consistent integer allocation."""
    if not base.get("GP") or any(base.get(k) != scoring.get(k) for k in ("GP", "FGM", "FGA")):
        return {}
    twos = difference(base.get("FGM"), base.get("FG3M"))
    threes = number(base.get("FG3M"))
    points = [0, 0]
    for made, field, multiplier in ((twos, "2PM", 2), (threes, "3PM", 3)):
        if made is None or made < 0 or not made.is_integer():
            return {}
        if not made:
            continue
        shares = [number(scoring.get("PCT_" + side + "_" + field)) for side in ("AST", "UAST")]
        if any(v is None or not 0 <= v <= 1 for v in shares):
            return {}
        # API rounds to thousandths. Check both ends of the rounding interval.
        lo, hi = max(0, math.ceil((shares[0]-.000500001)*made)), min(made, math.floor((shares[0]+.000500001)*made))
        if lo != hi or abs((made-lo)/made - shares[1]) > .000500001:
            return {}
        points[0] += lo * multiplier
        points[1] += (made - lo) * multiplier
    if base.get("FTM") is None or sum(points) + base["FTM"] != base.get("PTS"):
        return {}
    return {"assisted_ppg": points[0]/base["GP"], "unassisted_ppg": points[1]/base["GP"]}


def cross_source_metrics(db, scope, bases):
    """Require matching league-wide samples and explicit on-court denominators."""
    possessions = {}
    for r in db.execute("""SELECT * FROM nba_api_facts WHERE season=? AND season_type=?
           AND grain='player_season' AND ((endpoint_key='league_player_stats' AND variant_key IN ('advanced','scoring'))
             OR (endpoint_key='tracking' AND variant_key='passing')
             OR (endpoint_key='shot_locations' AND variant_key='opponent')) ORDER BY variant_key""", scope):
        pid = r["player_id"]
        base = bases.get(pid)
        if not base or str(base.get("TEAM_ID")) != r["team_id"]:
            continue
        raw = json.loads(r["payload_json"])
        key = r["variant_key"]
        if key == "opponent":
            # These are opposing attempts while the player was on court.
            # No primary defender is inferred from the on-court shot table.
            if str(base.get("TEAM_ID")) != r["team_id"]:
                continue
            attempts = [number(raw.get(s + "_OPP_FGA"))
                        for s in ("Restricted Area", "In The Paint (Non-RA)", "Mid-Range")]
            if None not in attempts and min(attempts) >= 0:
                pct = ratio(base.get("BLK"),sum(attempts))
                if pct is not None and 0 <= pct <= 1:
                    yield r, {"blk_pct": pct}
        elif key == "scoring":
            yield r, assisted_points(base, raw)
        elif base.get("GP") and raw.get("GP") == base["GP"]:
            if key == "advanced":
                possessions[pid] = raw.get("POSS")
                pct = ratio(base.get("STL"),possessions[pid])
                if pct is not None and 0 <= pct <= 1:
                    yield r, {"stl_pct": pct}
            elif key == "passing":
                counts = [number(raw.get(k)) for k in ("AST","FT_AST","SECONDARY_AST")]
                if None not in counts and sum(counts) == raw.get("AST_ADJ"):
                    pct = ratio(sum(counts),possessions.get(pid))
                    if pct is not None:
                        yield r, {"adjusted_assist_ratio": 100*pct}
