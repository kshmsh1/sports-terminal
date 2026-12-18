#!/usr/bin/env python3
"""Collect modern NBA Stats data and materialize Sports Terminal metric overlays.

The historical warehouse remains the long-run source of truth. This pipeline adds a
separate modern NBA.com/nba_api layer for tracking, hustle, clutch, shot-profile,
play-type and related fields that do not exist in the historical season tables.

Design rules:
- regular season and playoffs are always separate scopes;
- every raw result row is archived before transformation;
- failures are recorded without deleting prior successful scopes;
- collection is rate limited and never runs live in CI;
- only reviewed deterministic recipes may materialize terminal metrics.
"""

from __future__ import annotations

import argparse
from contextlib import closing
try:
    from tools import phase4_cache
except ModuleNotFoundError:
    import phase4_cache
import gzip
import hashlib
import importlib
import inspect
import json
import re
import sqlite3
import sys
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from importlib import metadata
from pathlib import Path
from typing import Any, Iterable

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = ROOT / "data" / "warehouse" / "nba_api_modern.sqlite"
DEFAULT_PLAN = ROOT / "assets" / "data" / "nba" / "metadata" / "nba_api_collection_plan.json"
DEFAULT_RECIPES = ROOT / "assets" / "data" / "nba" / "metadata" / "nba_api_metric_recipes.json"

SEASON_TYPE_LABELS = {
    "regular": "Regular Season",
    "playoffs": "Playoffs",
}

PARAMETER_CANDIDATES: dict[str, tuple[str, ...]] = {
    "season": ("season", "season_nullable", "season_all_time"),
    "season_type": ("season_type_all_star", "season_type_nullable", "season_type"),
    "league_id": ("league_id", "league_id_nullable"),
    "per_mode": ("per_mode_detailed", "per_mode_simple", "per_mode_simple_nullable", "per_mode_nullable", "per_mode"),
    "measure_type": ("measure_type_detailed_defense", "measure_type_simple", "measure_type_player_game_logs_nullable", "measure_type_nullable", "measure_type"),
    "opponent_team_id": ("opponent_team_id", "opp_team_id_nullable"),
    "defense_category": ("defense_category",),
    "pt_measure_type": ("pt_measure_type",),
    "player_or_team": ("player_or_team", "player_or_team_abbreviation", "player_or_team_abbreviation_nullable"),
    "clutch_time": ("clutch_time",),
    "ahead_behind": ("ahead_behind",),
    "point_diff": ("point_diff",),
    "distance_range": ("distance_range",),
    "play_type": ("play_type_nullable", "play_type"),
    "type_grouping": ("type_grouping_nullable", "type_grouping"),
}

PLAYER_ID_KEYS = ("PLAYER_ID", "CLOSE_DEF_PERSON_ID", "PERSON_ID", "personId", "playerId", "VS_PLAYER_ID")
PLAYER_NAME_KEYS = (
    "PLAYER_NAME", "CLOSE_DEF_PERSON_NAME", "VS_PLAYER_NAME",
    "PLAYER_NAME_LAST_FIRST",
    "PLAYER",
    "playerName",
    "name",
)
TEAM_ID_KEYS = ("TEAM_ID", "teamId", "PLAYER_LAST_TEAM_ID")
TEAM_ABBR_KEYS = ("TEAM_ABBREVIATION", "teamAbbreviation", "PLAYER_LAST_TEAM_ABBREVIATION", "TEAM_ABBR", "teamTricode", "TEAM")

@dataclass(frozen=True)
class EndpointPlan:
    key: str
    module: str
    class_name: str
    datasets: tuple[str, ...]
    first_season: str
    enabled: bool
    variants: tuple[dict[str, Any], ...]
    notes: str = ""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=60)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    db.execute("PRAGMA journal_mode = WAL")
    db.execute("PRAGMA synchronous = NORMAL")
    return db


def init_db(db: sqlite3.Connection) -> None:
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS nba_api_collection_runs (
          run_id TEXT PRIMARY KEY,
          started_at TEXT NOT NULL,
          completed_at TEXT,
          status TEXT NOT NULL,
          package_version TEXT NOT NULL,
          plan_version INTEGER NOT NULL,
          request_count INTEGER NOT NULL DEFAULT 0,
          success_count INTEGER NOT NULL DEFAULT 0,
          failure_count INTEGER NOT NULL DEFAULT 0,
          notes TEXT NOT NULL DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS nba_api_requests (
          request_id TEXT PRIMARY KEY,
          run_id TEXT NOT NULL REFERENCES nba_api_collection_runs(run_id) ON DELETE CASCADE,
          endpoint_key TEXT NOT NULL,
          endpoint_module TEXT NOT NULL,
          endpoint_class TEXT NOT NULL,
          season TEXT NOT NULL,
          season_type TEXT NOT NULL,
          variant_key TEXT NOT NULL,
          kwargs_json TEXT NOT NULL,
          status TEXT NOT NULL,
          error TEXT NOT NULL DEFAULT '',
          started_at TEXT NOT NULL,
          completed_at TEXT,
          response_sha256 TEXT NOT NULL DEFAULT '',
          result_set_count INTEGER NOT NULL DEFAULT 0,
          row_count INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS nba_api_result_sets (
          request_id TEXT NOT NULL REFERENCES nba_api_requests(request_id) ON DELETE CASCADE,
          dataset TEXT NOT NULL,
          headers_json TEXT NOT NULL,
          row_count INTEGER NOT NULL,
          PRIMARY KEY(request_id, dataset)
        );

        CREATE TABLE IF NOT EXISTS nba_api_raw_rows (
          request_id TEXT NOT NULL REFERENCES nba_api_requests(request_id) ON DELETE CASCADE,
          endpoint_key TEXT NOT NULL,
          endpoint_class TEXT NOT NULL,
          dataset TEXT NOT NULL,
          season TEXT NOT NULL,
          season_type TEXT NOT NULL,
          variant_key TEXT NOT NULL,
          row_number INTEGER NOT NULL,
          player_id TEXT NOT NULL DEFAULT '',
          player_name TEXT NOT NULL DEFAULT '',
          team_id TEXT NOT NULL DEFAULT '',
          team_abbreviation TEXT NOT NULL DEFAULT '',
          payload_json TEXT NOT NULL,
          PRIMARY KEY(request_id, dataset, row_number)
        );

        CREATE TABLE IF NOT EXISTS nba_api_metric_values (
          season TEXT NOT NULL,
          season_type TEXT NOT NULL,
          player_id TEXT NOT NULL,
          player_name TEXT NOT NULL DEFAULT '',
          team_id TEXT NOT NULL DEFAULT '',
          team_abbreviation TEXT NOT NULL DEFAULT '',
          metric_key TEXT NOT NULL,
          metric_value REAL NOT NULL,
          source_endpoint TEXT NOT NULL,
          source_dataset TEXT NOT NULL,
          variant_key TEXT NOT NULL DEFAULT '',
          recipe_status TEXT NOT NULL,
          operation TEXT NOT NULL,
          recipe_priority INTEGER NOT NULL,
          request_id TEXT NOT NULL,
          materialized_at TEXT NOT NULL,
          PRIMARY KEY(
            season, season_type, player_id, team_id, metric_key,
            source_endpoint, source_dataset, variant_key
          )
        );

        CREATE TABLE IF NOT EXISTS nba_api_metric_inputs (
          season TEXT NOT NULL, season_type TEXT NOT NULL, player_id TEXT NOT NULL,
          metric_key TEXT NOT NULL, request_id TEXT NOT NULL REFERENCES nba_api_requests,
          PRIMARY KEY(season,season_type,player_id,metric_key,request_id)
        ) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS nba_api_responses (
          request_id TEXT PRIMARY KEY REFERENCES nba_api_requests ON DELETE CASCADE,
          json_gzip BLOB NOT NULL
        );
        CREATE TABLE IF NOT EXISTS nba_api_active (
          season TEXT, season_type TEXT, endpoint_key TEXT, variant_key TEXT,
          request_id TEXT NOT NULL UNIQUE REFERENCES nba_api_requests ON DELETE CASCADE,
          PRIMARY KEY(season, season_type, endpoint_key, variant_key)
        );
        CREATE TABLE IF NOT EXISTS nba_api_fact_keys (
          request_id TEXT, dataset TEXT, row_number INTEGER, grain TEXT NOT NULL,
          entity_id TEXT NOT NULL, game_id TEXT NOT NULL, members TEXT NOT NULL,
          PRIMARY KEY(request_id, dataset, row_number),
          UNIQUE(request_id, dataset, grain, entity_id),
          FOREIGN KEY(request_id,dataset,row_number)
            REFERENCES nba_api_raw_rows ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_nba_api_grain ON nba_api_fact_keys(grain,request_id);
        CREATE INDEX IF NOT EXISTS idx_nba_api_game ON nba_api_fact_keys(game_id,grain);
        CREATE VIEW IF NOT EXISTS nba_api_facts AS
          SELECT r.*,k.grain,k.entity_id,k.game_id,k.members FROM nba_api_raw_rows r
            JOIN nba_api_active a USING(request_id)
            JOIN nba_api_fact_keys k USING(request_id,dataset,row_number);
        CREATE INDEX IF NOT EXISTS idx_nba_api_raw_scope
          ON nba_api_raw_rows(season, season_type, endpoint_class, dataset);
        CREATE INDEX IF NOT EXISTS idx_nba_api_raw_player
          ON nba_api_raw_rows(player_id, season, season_type);
        CREATE INDEX IF NOT EXISTS idx_nba_api_metric_scope
          ON nba_api_metric_values(season, season_type, metric_key, player_id);
        CREATE INDEX IF NOT EXISTS idx_nba_api_metric_player
          ON nba_api_metric_values(player_id, season, season_type);
        CREATE INDEX IF NOT EXISTS idx_nba_api_requests_scope
          ON nba_api_requests(season, season_type, endpoint_key, status);
        """
    )
    db.commit()


def package_version() -> str:
    try:
        return metadata.version("nba_api")
    except metadata.PackageNotFoundError:
        return "not-installed"


def load_plan(path: Path) -> tuple[int, str, list[EndpointPlan]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    rows = payload.get("endpoints")
    if not isinstance(rows, list):
        raise RuntimeError(f"Collection plan has no endpoints list: {path}")
    plans: list[EndpointPlan] = []
    for raw in rows:
        if not isinstance(raw, dict):
            continue
        plans.append(
            EndpointPlan(
                key=str(raw.get("key") or ""),
                module=str(raw.get("module") or ""),
                class_name=str(raw.get("class") or ""),
                datasets=tuple(str(value) for value in raw.get("datasets") or []),
                first_season=str(raw.get("first_season") or "1946-47"),
                enabled=raw.get("enabled") is not False,
                variants=tuple(
                    dict(value) for value in (raw.get("variants") or [{"key": "default"}])
                    if isinstance(value, dict)
                ),
                notes=str(raw.get("notes") or ""),
            )
        )
    return int(payload.get("version") or 1), str(payload.get("nba_api_version") or ""), plans


def load_recipes(path: Path) -> list[dict[str, Any]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    rows = payload.get("recipes")
    if not isinstance(rows, list):
        raise RuntimeError(f"Metric recipe file has no recipes list: {path}")
    return [dict(row) for row in rows if isinstance(row, dict)]


def season_start(label: str) -> int:
    match = re.match(r"^(\d{4})-(\d{2}|\d{4})$", label.strip())
    if not match:
        raise ValueError(f"Invalid NBA season label: {label}")
    year = int(match.group(1))
    if label != season_label(year) or year < 1946 or year > 2025:
        raise ValueError(f"Phase 4 supports seasons 1946-47 through 2025-26: {label}")
    return year


def season_label(start: int) -> str:
    return f"{start}-{str(start + 1)[-2:]}"


def season_range(start: str, end: str) -> list[str]:
    first = season_start(start)
    last = season_start(end)
    if last < first:
        raise ValueError("--to-season must not precede --from-season")
    return [season_label(year) for year in range(first, last + 1)]


# Object-array feeds without constructors in nba_api 1.11.4.
EXTRA_FEEDS = {"leverageleaders", "shotqualityleaders", "zonedefenseteamleaders", "handlescore"}


class _Leaders:
    def __init__(self, season, season_type, league_id, timeout, get_request=False):
        self.parameters = {"Season": season, "SeasonType": season_type, "LeagueID": league_id}


class _Quality(_Leaders):
    def __init__(self, season, season_type, league_id, timeout, team_id, get_request=False):
        super().__init__(season, season_type, league_id, timeout)
        self.parameters["TeamID"] = team_id


class _Zones(_Leaders):
    def __init__(self, season, season_type, league_id, timeout, zone_type, get_request=False):
        super().__init__(season, season_type, league_id, timeout)
        if zone_type not in {"offense", "defense"}:
            raise ValueError("Unknown zone split")
        self.parameters["type"] = zone_type


def _endpoint_class(plan: EndpointPlan):
    if plan.module in EXTRA_FEEDS:
        return {"shotqualityleaders": _Quality, "zonedefenseteamleaders": _Zones}.get(plan.module, _Leaders)
    module = importlib.import_module(f"nba_api.stats.endpoints.{plan.module}")
    endpoint_class = getattr(module, plan.class_name, None)
    if endpoint_class is None:
        raise RuntimeError(f"nba_api endpoint class not found: {plan.module}.{plan.class_name}")
    return endpoint_class


def _declared_datasets(endpoint_class: Any) -> set[str]:
    expected = getattr(endpoint_class, "expected_data", None)
    if isinstance(expected, dict):
        return {str(key) for key in expected}
    return set()


def _supported_parameter(signature: inspect.Signature, semantic: str) -> str | None:
    for candidate in PARAMETER_CANDIDATES.get(semantic, (semantic, semantic + "_nullable")):
        if candidate in signature.parameters:
            return candidate
    return None


def resolve_kwargs(
    endpoint_class: Any,
    season: str,
    season_type: str,
    variant: dict[str, Any],
    timeout: float,
) -> tuple[dict[str, Any], list[str], list[str]]:
    signature = inspect.signature(endpoint_class.__init__)
    kwargs: dict[str, Any] = {}
    notes: list[str] = []

    common = {
        "season": season,
        "season_type": SEASON_TYPE_LABELS[season_type],
        "league_id": "00",
    }
    for semantic, value in common.items():
        parameter = _supported_parameter(signature, semantic)
        if parameter:
            kwargs[parameter] = value

    for semantic, value in variant.items():
        if semantic == "key":
            continue
        parameter = _supported_parameter(signature, semantic)
        if parameter:
            kwargs[parameter] = value
        else:
            notes.append(f"variant semantic '{semantic}' is not accepted by constructor")

    if "timeout" in signature.parameters:
        kwargs["timeout"] = timeout

    missing_required: list[str] = []
    for name, parameter in signature.parameters.items():
        if name == "self" or name in kwargs:
            continue
        if parameter.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
            continue
        if parameter.default is inspect.Parameter.empty:
            missing_required.append(name)

    missing_required.extend(notes)
    for semantic in ("season", "season_type"):
        if semantic == "season_type" and "season_all_time" in signature.parameters:
            continue
        if not _supported_parameter(signature, semantic):
            missing_required.append(f"unsupported scope: {semantic}")
    return kwargs, notes, missing_required


def variants_for(plan, season, segment, db=None, full=False):
    """Expand the regular-season team partitions using IDs from the scope itself."""
    if plan.key == "combine" and segment == "playoffs":
        return
    if (plan.key not in ("on_off", "lineups", "shot_chart")
            or (plan.key == "shot_chart" and segment != "regular")
            or (plan.key == "lineups" and segment != "regular" and not full)):
        yield from plan.variants
        return
    teams = []
    if db is not None:
        teams = [int(r[0]) for r in db.execute("""
            SELECT DISTINCT team_id FROM nba_api_raw_rows WHERE request_id IN (
                SELECT request_id FROM nba_api_requests WHERE season=? AND season_type=?
                AND endpoint_key IN ('league_team_stats','player_game_logs') AND variant_key='base'
                AND status='success') AND team_id <> '' ORDER BY team_id""", (season, segment))]
    if season == "2025-26":
        teams = list(range(1610612737, 1610612767))  # Verified against the base game log.
    if segment == "playoffs" and season == "2025-26" and len(teams) == 30:
        teams = [1610612737, 1610612738, 1610612739, 1610612743, 1610612745, 1610612747,
                 1610612750, 1610612752, 1610612753, 1610612755, 1610612756, 1610612757,
                 1610612759, 1610612760, 1610612761, 1610612765]
    for variant in plan.variants:
        if plan.key == "lineups" or not teams:
            yield variant
        expand = plan.key in ("shot_chart","on_off")
        if plan.key=="lineups":
            # Team partitions only where the league response is capped or where
            # five-player stints must be independently reconciled. Existing
            # partitions are retained even when a later league refresh shrinks.
            expand = variant["key"]=="5_base" and segment=="regular"
            if full and db is not None:
                r=db.execute("""SELECT max(row_count) FROM nba_api_requests
                    WHERE season=? AND season_type=? AND endpoint_key='lineups'
                    AND variant_key=? AND status='success'""",(season,segment,variant["key"])).fetchone()
                expand |= (r[0] or 0)>=2000
                if db.execute("""SELECT 1 FROM nba_api_requests WHERE season=? AND season_type=?
                    AND endpoint_key='lineups' AND variant_key GLOB ? AND status='success' LIMIT 1""",
                    (season,segment,variant["key"]+"_[0-9]*")).fetchone():
                    expand=True
            elif full:
                expand=True
        if expand:
            for team in teams:
                yield dict(variant, team_id=team, key=f"{variant['key']}_{team}")


def dry_run_plan(
    plans: list[EndpointPlan],
    selected_keys: set[str],
    include_disabled: bool,
    season: str,
    season_type: str,
    timeout: float,
) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    errors = 0
    for plan in plans:
        if season_start(season) < season_start(plan.first_season):
            continue
        if selected_keys and plan.key not in selected_keys:
            continue
        if not plan.enabled and not include_disabled:
            continue
        try:
            endpoint_class = _endpoint_class(plan)
            declared = _declared_datasets(endpoint_class)
            missing_datasets = [
                dataset for dataset in plan.datasets if declared and dataset not in declared
            ]
            variants = []
            requests_seen = set()
            for variant in variants_for(plan, season, season_type):
                kwargs, notes, missing_required = resolve_kwargs(
                    endpoint_class, season, season_type, variant, timeout
                )
                if not missing_required:
                    url, params = wire_request(plan, endpoint_class, kwargs)
                    if (params.get("Season", params.get("SeasonYear")) != season or
                            (plan.key != "combine" and params.get("SeasonType") != SEASON_TYPE_LABELS[season_type])):
                        missing_required.append("lost season or segment in HTTP parameters")
                    signature = (url, json.dumps(params, sort_keys=True))
                    if signature in requests_seen:
                        missing_required.append("duplicate wire request")
                    requests_seen.add(signature)
                valid = not missing_required
                if not valid:
                    errors += 1
                variants.append(
                    {
                        "key": str(variant.get("key") or "default"),
                        "valid": valid,
                        "kwargs": kwargs,
                        "notes": notes,
                        "missing_required": missing_required,
                    }
                )
            if missing_datasets:
                errors += len(missing_datasets)
            rows.append(
                {
                    "endpoint_key": plan.key,
                    "class": plan.class_name,
                    "enabled": plan.enabled,
                    "declared_datasets": sorted(declared),
                    "missing_datasets": missing_datasets,
                    "variants": variants,
                    "notes": plan.notes,
                }
            )
        except Exception as exc:
            errors += 1
            rows.append(
                {
                    "endpoint_key": plan.key,
                    "class": plan.class_name,
                    "enabled": plan.enabled,
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )
    return {"package_version": package_version(), "errors": errors, "endpoints": rows}


def wire_request(plan, endpoint_class, kwargs):
    # Use the pinned constructors to build the exact NBA parameters. Read the
    # response before DataSet conversion to retain nested headers and event metadata.
    instance = endpoint_class(**kwargs, get_request=False)
    params = dict(instance.parameters)
    if plan.module == "dunkscoreleaders":
        params = {k: v for k, v in params.items() if v != ""}
    if plan.module == "playergamelogs":
        params.update(ISTRound="", PaceAdjust="N", Rank="N", PlusMinus="N")
        params.pop("PlayerID", None)
        params.pop("TeamID", None)
    if plan.module == "leaguedashlineups":
        params.update(ISTRound="")
    return getattr(instance, "endpoint", plan.module), params


def fetch_payload(plan, endpoint_class, kwargs):
    import requests
    from nba_api.stats.library.http import STATS_HEADERS
    endpoint, params = wire_request(plan, endpoint_class, kwargs)
    response = requests.get("https://stats.nba.com/stats/" + endpoint,
                            params=sorted(params.items()), headers=STATS_HEADERS,
                            timeout=kwargs["timeout"], allow_redirects=False)
    response.raise_for_status()
    if response.status_code != 200:
        raise ValueError("Unexpected HTTP status " + str(response.status_code))
    return response.json()


def _result_sets(payload: dict[str, Any]) -> list[dict[str, Any]]:
    candidates: list[Any] = []
    if isinstance(payload.get("resultSets"), list):
        candidates.extend(payload["resultSets"])
    elif isinstance(payload.get("resultSets"), dict):
        candidates.append(payload["resultSets"])
    if isinstance(payload.get("resultSet"), list):
        candidates.extend(payload["resultSet"])
    elif isinstance(payload.get("resultSet"), dict):
        candidates.append(payload["resultSet"])
    if not candidates:
        for name, value in payload.items():
            if isinstance(value, dict) and ("rowSet" in value or "headers" in value):
                item = dict(value)
                item.setdefault("name", name)
                candidates.append(item)
    if not candidates:
        for name in ("leaders", "shots", "teamZoneDefense", "handleScores", "dunks"):
            value = payload.get(name)
            if isinstance(value, list) and all(isinstance(row, dict) for row in value):
                candidates.append({"name": name, "rowSet": value})
    return [dict(item) for item in candidates if isinstance(item, dict)]


def _row_objects(
    result_set: dict[str, Any],
) -> tuple[list[str], list[dict[str, Any]]]:
    headers = result_set.get("headers", [])
    if not isinstance(headers, list):
        raise ValueError("Invalid headers")
    if headers and isinstance(headers[0], dict):
        if len(headers) != 2:
            raise ValueError("Unknown grouped header layout")
        groups, detail = headers
        headers = list(detail["columnNames"])
        offset, width = int(groups["columnsToSkip"]), int(groups["columnSpan"])
        names = groups["columnNames"]
        if offset < 0 or width < 1 or len(headers) != offset + width * len(names):
            raise ValueError("Grouped header width mismatch")
        for i in range(offset, len(headers)):
            headers[i] = names[(i - offset) // width] + "_" + headers[i]
    if any(not isinstance(key, str) or not key.strip() for key in headers) or len(set(headers)) != len(headers):
        raise ValueError("Duplicate or invalid NBA header")
    data = result_set.get("rowSet", result_set.get("rows"))
    if not isinstance(data, list):
        raise ValueError("Missing row set")
    rows = []
    for item in data:
        if isinstance(item, dict) and item:
            rows.append(item)
        elif isinstance(item, (tuple, list)) and headers and len(item) == len(headers):
            rows.append(dict(zip(headers, item)))
        else:
            raise ValueError("Malformed NBA row or header width mismatch")
    if not headers and rows:
        headers = list(dict.fromkeys(key for row in rows for key in row))
    return headers, rows


def _ci_get(row: dict[str, Any], candidates: Iterable[str]) -> Any:
    lookup = {str(key).lower(): value for key, value in row.items()}
    for candidate in candidates:
        if candidate in row:
            return row[candidate]
        lowered = candidate.lower()
        if lowered in lookup:
            return lookup[lowered]
    return None


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _ensure_request_parent(
    db: sqlite3.Connection,
    *,
    request_id: str,
    run_id: str,
    plan: EndpointPlan,
    season: str,
    season_type: str,
    variant_key: str,
    kwargs: dict[str, Any],
    started_at: str,
) -> None:
    """Create the request parent before any result-set/raw-row child insert.

    This intentionally lives inside ``archive_response`` rather than only in the live
    collector loop so fixtures, replay tools and future callers cannot accidentally
    violate the same foreign-key ordering contract.
    """
    db.execute(
        """
        INSERT OR IGNORE INTO nba_api_requests(
          request_id,run_id,endpoint_key,endpoint_module,endpoint_class,season,season_type,
          variant_key,kwargs_json,status,error,started_at,completed_at,response_sha256,
          result_set_count,row_count
        ) VALUES (?,?,?,?,?,?,?,?,?,'running','',?,NULL,'',0,0)
        """,
        (
            request_id,
            run_id,
            plan.key,
            plan.module,
            plan.class_name,
            season,
            season_type,
            variant_key,
            json.dumps(kwargs, sort_keys=True, default=str),
            started_at,
        ),
    )


def archive_response(
    db: sqlite3.Connection,
    *,
    request_id: str,
    run_id: str,
    plan: EndpointPlan,
    season: str,
    season_type: str,
    variant_key: str,
    kwargs: dict[str, Any],
    payload: dict[str, Any],
    started_at: str,
) -> tuple[int, int, str]:
    if not isinstance(payload, dict):
        raise ValueError("Response must be an object")
    params = payload.get("parameters") or payload.get("params") or {}
    if isinstance(params, dict):
        year = _ci_get(params, ("SeasonYear", "Season"))
        segment = _ci_get(params, ("SeasonType",))
        if year and str(year) not in (season, season[:4]) or segment and segment != SEASON_TYPE_LABELS[season_type]:
            raise ValueError("Wrong season or segment")
        for field, value in (("PlayerOrTeam", "player_or_team"), ("PlayType", "play_type"),
                             ("TypeGrouping", "type_grouping"), ("MeasureType", "measure_type"),
                             ("PerMode", "per_mode"), ("GroupQuantity", "group_quantity"),
                             ("PtMeasureType", "pt_measure_type"), ("DefenseCategory", "defense_category"),
                             ("type", "zone_type"), ("CloseDefDistRange", "close_def_dist_range"),
                             ("ShotClockRange", "shot_clock_range"), ("DribbleRange", "dribble_range"),
                             ("TouchTimeRange", "touch_time_range")):
            actual = _ci_get(params, (field,))
            expected = next((kwargs[k] for k in PARAMETER_CANDIDATES.get(value, (value, value + "_nullable")) if k in kwargs), None)
            if expected is not None and actual is not None and str(expected).lower() != str(actual).lower():
                raise ValueError(f"Wrong {field}: {actual} vs {expected}")
    _ensure_request_parent(
        db,
        request_id=request_id,
        run_id=run_id,
        plan=plan,
        season=season,
        season_type=season_type,
        variant_key=variant_key,
        kwargs=kwargs,
        started_at=started_at,
    )
    serialized = json.dumps(
        payload,
        separators=(",", ":"),
        sort_keys=True,
        default=str, allow_nan=False,
    )
    digest = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
    sets = _result_sets(payload)
    if not sets:
        raise ValueError("Unrecognized NBA response structure")
    if plan.datasets and not any(t.get("name") in plan.datasets for t in sets):
        raise ValueError(f"Wrong result dataset for {plan.key}")
    db.execute("INSERT INTO nba_api_responses VALUES (?,?)",
               (request_id, gzip.compress(serialized.encode(), compresslevel=2, mtime=0)))
    total_rows = 0
    for index, result_set in enumerate(sets):
        dataset = str(
            result_set.get("name")
            or result_set.get("resultSetName")
            or f"dataset_{index}"
        )
        headers, rows = _row_objects(result_set)
        db.execute(
            "INSERT INTO nba_api_result_sets(request_id,dataset,headers_json,row_count) VALUES (?,?,?,?)",
            (request_id, dataset, json.dumps(headers), len(rows)),
        )
        for row_number, row in enumerate(rows):
            db.execute(
                """
                INSERT INTO nba_api_raw_rows(
                  request_id,endpoint_key,endpoint_class,dataset,season,season_type,variant_key,
                  row_number,player_id,player_name,team_id,team_abbreviation,payload_json
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    request_id,
                    plan.key,
                    plan.class_name,
                    dataset,
                    season,
                    season_type,
                    variant_key,
                    row_number,
                    _text(_ci_get(row, PLAYER_ID_KEYS)),
                    _text(_ci_get(row, PLAYER_NAME_KEYS)) or
                    " ".join(_text(row.get(k)) for k in ("FIRSTNAME", "LASTNAME")).strip(),
                    _text(_ci_get(row, TEAM_ID_KEYS)),
                    _text(_ci_get(row, TEAM_ABBR_KEYS)),
                    json.dumps(
                        row,
                        separators=(",", ":"),
                        sort_keys=True,
                        default=str,
                    ),
                ),
            )
        total_rows += len(rows)
    db.execute(
        """
        UPDATE nba_api_requests
        SET status=?,error='',completed_at=?,response_sha256=?,
            result_set_count=?,row_count=?
        WHERE request_id=?
        """,
        ("success" if total_rows else "empty", now_iso(), digest, len(sets), total_rows, request_id),
    )
    if total_rows:
        index_facts(db, request_id)
    db.commit()
    return len(sets), total_rows, digest


def record_failure(
    db: sqlite3.Connection,
    *,
    request_id: str,
    run_id: str,
    plan: EndpointPlan,
    season: str,
    season_type: str,
    variant_key: str,
    kwargs: dict[str, Any],
    started_at: str,
    error: str,
) -> None:
    db.execute(
        """
        INSERT OR REPLACE INTO nba_api_requests(
          request_id,run_id,endpoint_key,endpoint_module,endpoint_class,season,season_type,
          variant_key,kwargs_json,status,error,started_at,completed_at,response_sha256,
          result_set_count,row_count
        ) VALUES (?,?,?,?,?,?,?,?,?,'failure',?,?,?,'',0,0)
        """,
        (
            request_id,
            run_id,
            plan.key,
            plan.module,
            plan.class_name,
            season,
            season_type,
            variant_key,
            json.dumps(kwargs, sort_keys=True, default=str),
            error,
            started_at,
            now_iso(),
        ),
    )
    db.commit()


def ident(value):
    token = _text(value)
    return token if token.isdigit() and int(token) > 0 else ""


def fact_key(row, kwargs):
    ep = row["endpoint_key"]
    pid, tid = ident(row["player_id"]), ident(row["team_id"])
    if ep == "combine":
        if row["player_id"] == "-1":
            return "unmatched_combine", str(row["row_number"]), "", ""
        if not pid or str(json.loads(row["payload_json"])["SEASON"]) != row["season"][:4]:
            raise ValueError("Wrong combine year or missing player")
        return "combine", pid, "", ""
    if ep == "on_off":
        if not tid or tid != str(kwargs["team_id"]):
            raise ValueError("Wrong on/off team")
        if not pid and row["dataset"] == "OverallTeamPlayerOnOffSummary":
            return "team_summary", tid, "", ""
        status = json.loads(row["payload_json"])["COURT_STATUS"]
        if status not in ("On", "Off") or not pid:
            raise ValueError("Invalid on/off player")
        return "on_off", f"{pid}:{tid}:{status}", "", ""
    if ep in ("lineups", "shot_chart"):
        team_limit = kwargs.get("team_id") or kwargs.get("team_id_nullable")
        if team_limit and str(team_limit) != tid and row["dataset"] != "LeagueAverages":
            raise ValueError("Wrong team in partition")
    if ep == "shot_chart" and row["dataset"] == "LeagueAverages":
        return "league_zone", str(row["row_number"]), "", ""
    if ep in ("player_game_logs", "handle_score", "dunk_tracking", "shot_chart"):
        data = json.loads(row["payload_json"])
        gid = ident(_ci_get(data, ("GAME_ID", "gameId"))).zfill(10)
        prefix = "002" if row["season_type"] == "regular" else "004"
        if not tid or not pid or len(gid) != 10 or not gid.startswith(prefix + row["season"][2:4]):
            raise ValueError(f"Wrong game identity for {ep}: {gid}")
        key = f"{gid}:{tid}:{pid}"
        if ep == "player_game_logs":
            return "player_game", key, gid, ""
        if ep == "shot_chart":
            event = ident(data["GAME_EVENT_ID"])
            if not event or data["SHOT_ATTEMPTED_FLAG"] != 1 or data["SHOT_MADE_FLAG"] not in (0, 1):
                raise ValueError("Invalid shot event")
            return "shot", f"{gid}:{event}", gid, ""
        if ep == "handle_score":
            event = (data.get("VIDEO_DATA") or {}).get("GUID") or data.get("POSSESSION")
        else:
            event = data.get("eventNum")
        if not _text(event):
            raise ValueError("Event without source identifier")
        if ep == "dunk_tracking":
            event = f"{event}:{data['period']}:{data['gameClockTime']}"
        return "event", f"{key}:{event}", gid, ""
    if ep == "lineups":
        raw = json.loads(row["payload_json"])["GROUP_ID"]
        members = sorted(_text(raw).strip("-").split("-"), key=int)
        if (not tid or not all(ident(n) for n in members) or len(set(members)) != len(members)
                or len(members) != int(kwargs["group_quantity"])):
            raise ValueError("Invalid lineup identity")
        group = "-".join(members)
        return "lineup", f"{tid}:{group}", "", group
    if ep == "synergy_play_types":
        data = json.loads(row["payload_json"])
        for field, param in (("PLAY_TYPE", "play_type_nullable"), ("TYPE_GROUPING", "type_grouping_nullable")):
            if str(data.get(field)).lower() != str(kwargs[param]).lower():
                raise ValueError("Synergy play type or grouping mismatch")
    team = (ep.startswith("team_") or ep in ("league_team_stats", "zone_defense")
            or kwargs.get("player_or_team") == "Team" or kwargs.get("player_or_team_abbreviation") == "T")
    if team and tid and not pid:
        return "team_season", tid, "", ""
    if not team and pid:
        return "player_season", f"{pid}:{tid}", "", ""
    raise ValueError(f"Missing or ambiguous {ep} identity")


def index_facts(db, request_id):
    request = db.execute("SELECT * FROM nba_api_requests WHERE request_id=?", (request_id,)).fetchone()
    kwargs = json.loads(request["kwargs_json"])
    rows = db.execute("SELECT * FROM nba_api_raw_rows WHERE request_id=?", (request_id,))
    def keys():
        seen = {}
        for row in rows:
            fact = fact_key(row, kwargs)
            identity = (row["dataset"], *fact[:2])
            digest = hashlib.sha256(row["payload_json"].encode()).digest()
            prior = seen.get(identity)
            if prior:
                if prior[0] == digest and prior[2] == fact:
                    # Preserve the original raw rows, but index one observation.
                    continue
                old = db.execute("""SELECT payload_json FROM nba_api_raw_rows
                    WHERE request_id=? AND dataset=? AND row_number=?""",
                    (request_id, row["dataset"], prior[1])).fetchone()
                a, b = json.loads(old[0]), json.loads(row["payload_json"])
                fields = sorted(k for k in a.keys() | b.keys() if a.get(k) != b.get(k))
                raise ValueError(f"Conflicting fact identity: {identity!r}; rows "
                                 f"{prior[1]}, {row['row_number']}; differing fields {fields}")
            seen[identity] = (digest, row["row_number"], fact)
            yield (request_id, row["dataset"], row["row_number"], *fact)
    db.executemany("INSERT INTO nba_api_fact_keys VALUES(?,?,?,?,?,?,?)", keys())


def semantic(kwargs):
    return {k: v for k, v in kwargs.items() if k != "timeout"}


def cached(db, plan, season, segment, key, kwargs):
    for row in db.execute("""SELECT * FROM nba_api_requests WHERE season=? AND season_type=?
            AND endpoint_key=? AND variant_key=? AND status='success' AND row_count>0
            ORDER BY completed_at DESC, rowid DESC""", (season, segment, plan.key, key)):
        if semantic(json.loads(row["kwargs_json"])) != semantic(kwargs):
            continue
        rid = row["request_id"]
        if db.execute("SELECT COUNT(*) FROM nba_api_raw_rows WHERE request_id=?", (rid,)).fetchone()[0] != row["row_count"]:
            continue
        if plan.key.endswith("shot_locations") and any(
                ("Restricted Area_OPP_FGA" if key == "opponent" else "Restricted Area_FGA")
                not in json.loads(r[0]) for r in db.execute(
                    "SELECT headers_json FROM nba_api_result_sets WHERE request_id=?", (rid,))):
            continue
        if plan.key == "defense_overall" and db.execute(
                "SELECT 1 FROM nba_api_raw_rows WHERE request_id=? AND player_id='' LIMIT 1", (rid,)).fetchone():
            continue
        return rid
    return None


def collect(
    db_path: Path,
    plan_version: int,
    plans: list[EndpointPlan],
    seasons: list[str],
    season_types: list[str],
    selected_keys: set[str],
    include_disabled: bool,
    delay: float,
    retries: int,
    timeout: float,
    replace_scope: bool,
    full_lineups: bool = False,
) -> dict[str, Any]:
    version = package_version()
    if version == "not-installed":
        raise RuntimeError(
            "nba_api is not installed. Use scripts/collect_nba_api_modern_stats.sh."
        )
    run_id = f"nbaapi_{uuid.uuid4().hex[:16]}"
    started = now_iso()
    with phase4_cache.collection_lock(db_path), closing(connect(db_path)) as db:
        init_db(db)
        db.execute(
            "INSERT INTO nba_api_collection_runs(run_id,started_at,status,package_version,plan_version) VALUES (?,?,?,?,?)",
            (run_id, started, "running", version, plan_version),
        )
        db.commit()

        request_count = success_count = failure_count = empty_count = skipped = 0
        blocked = False
        pause = 0
        for season in seasons:
            for season_type in season_types:
                for plan in plans:
                    if blocked:
                        break
                    if selected_keys and plan.key not in selected_keys:
                        continue
                    if not plan.enabled and not include_disabled:
                        continue
                    if season_start(season) < season_start(plan.first_season):
                        continue
                    try:
                        endpoint_class = _endpoint_class(plan)
                    except (ImportError, RuntimeError) as exc:
                        print(f"Unavailable endpoint {plan.key}: {exc}", file=sys.stderr)
                        failure_count += 1
                        request_count += 1
                        continue
                    for variant in variants_for(plan, season, season_type, db, full_lineups):
                        request_count += 1
                        variant_key = str(variant.get("key") or "default")
                        request_id = f"req_{uuid.uuid4().hex[:20]}"
                        request_started = now_iso()
                        kwargs, notes, missing = resolve_kwargs(
                            endpoint_class,
                            season,
                            season_type,
                            variant,
                            timeout,
                        )
                        if not missing and not replace_scope:
                            prior = cached(db, plan, season, season_type, variant_key, kwargs)
                            if not prior:
                                prior = any(semantic(json.loads(row[0])) == semantic(kwargs)
                                    for row in db.execute("""SELECT kwargs_json FROM nba_api_requests
                                    WHERE season=? AND season_type=? AND endpoint_key=? AND variant_key=?
                                    AND status IN ('empty','success') AND row_count=0 AND result_set_count>0""",
                                    (season,season_type,plan.key,variant_key)))
                            if prior:
                                skipped += 1
                                request_count -= 1
                                continue
                        if missing:
                            failure_count += 1
                            record_failure(
                                db,
                                request_id=request_id,
                                run_id=run_id,
                                plan=plan,
                                season=season,
                                season_type=season_type,
                                variant_key=variant_key,
                                kwargs=kwargs,
                                started_at=request_started,
                                error=(
                                    "Missing required constructor parameters: "
                                    f"{', '.join(missing)}; {'; '.join(notes)}"
                                ),
                            )
                            continue
                        print(f"{season} {season_type} {plan.key}/{variant_key}", file=sys.stderr, flush=True)
                        error = ""
                        pause = phase4_cache.reserve(db, delay)
                        while 0 < pause <= max(delay,6)+0.01:
                            time.sleep(pause)
                            pause = phase4_cache.reserve(db, delay)
                        if pause:
                            request_count -= 1
                            blocked = True
                            break
                        received = False
                        try:
                            payload = fetch_payload(plan, endpoint_class, kwargs)
                            received = True
                            _, count, _ = archive_response(
                                db,
                                request_id=request_id,
                                run_id=run_id,
                                plan=plan,
                                season=season,
                                season_type=season_type,
                                variant_key=variant_key,
                                kwargs=kwargs,
                                payload=payload,
                                started_at=request_started,
                            )
                            success_count += int(count > 0)
                            empty_count += int(count == 0)
                        except Exception as exc:
                            db.rollback()
                            phase4_cache.finish_attempt(db, delay, exc)
                            error = f"{type(exc).__name__}: {exc}"
                            blocked = not received
                        else:
                            phase4_cache.finish_attempt(db, delay)
                        if error:
                            failure_count += 1
                            record_failure(
                                db,
                                request_id=request_id,
                                run_id=run_id,
                                plan=plan,
                                season=season,
                                season_type=season_type,
                                variant_key=variant_key,
                                kwargs=kwargs,
                                started_at=request_started,
                                error=error,
                            )
                            print(error[:350], file=sys.stderr)
                            if blocked:
                                break

        status_value = (
            "success"
            if not blocked and failure_count == 0 and empty_count == 0
            else "partial"
            if success_count or skipped or empty_count
            else "failure"
        )
        db.execute(
            """
            UPDATE nba_api_collection_runs
            SET completed_at=?,status=?,request_count=?,success_count=?,failure_count=?
            WHERE run_id=?
            """,
            (
                now_iso(),
                status_value,
                request_count,
                success_count,
                failure_count,
                run_id,
            ),
        )
        db.commit()
        return {
            "run_id": run_id,
            "status": status_value,
            "package_version": version,
            "requests": request_count,
            "successes": success_count,
            "failures": failure_count, "empty": empty_count, "skipped": skipped, "blocked": blocked, "pause_seconds": round(pause,1),
            "database": str(db_path),
        }


def activate(db, season, segment, plans):
    """Choose one matching, nonempty revision per source. Upgrade v1 rows in place."""
    warnings = []
    db.execute("DELETE FROM nba_api_active WHERE season=? AND season_type=?", (season, segment))
    for plan in plans:
        if not plan.enabled or season_start(plan.first_season) > season_start(season):
            continue
        cls = _endpoint_class(plan)
        available = {r[0] for r in db.execute("""SELECT DISTINCT variant_key FROM nba_api_requests
            WHERE season=? AND season_type=? AND endpoint_key=? AND status='success'""", (season, segment, plan.key))}
        if not available:
            continue
        for variant in variants_for(plan, season, segment, db, full=True):
            if variant["key"] not in available:
                continue
            kwargs, _, errors = resolve_kwargs(cls, season, segment, variant, 30)
            if errors:
                raise ValueError(errors)
            rid = cached(db, plan, season, segment, variant["key"], kwargs)
            if not rid:
                continue
            if not db.execute("SELECT 1 FROM nba_api_fact_keys WHERE request_id=?", (rid,)).fetchone():
                db.execute("SAVEPOINT upgrade")
                try:
                    index_facts(db, rid)
                except (ValueError, KeyError, sqlite3.IntegrityError) as exc:
                    db.execute("ROLLBACK TO upgrade")
                    warnings.append(f"{plan.key}/{variant['key']}: {exc}")
                    continue
                finally:
                    db.execute("RELEASE upgrade")
            db.execute("INSERT INTO nba_api_active VALUES (?,?,?,?,?)",
                       (season, segment, plan.key, variant["key"], rid))
    return warnings


def materialize(db_path, recipe_path=DEFAULT_RECIPES, seasons=None, season_types=None, plans=None):
    try:
        from tools.phase4_modern_metrics import values, shot_metrics, related_metrics, cross_source_metrics
    except ModuleNotFoundError:
        from phase4_modern_metrics import values, shot_metrics, related_metrics, cross_source_metrics
    plans = plans or load_plan(DEFAULT_PLAN)[2]
    recipes = load_recipes(recipe_path)
    priorities = {r["metric"]: i for i, r in enumerate(recipes)}
    warnings = []
    keys, players = set(), set()
    inserted = 0
    with closing(connect(db_path)) as db:
        init_db(db)
        scopes = [(s, t) for s, t in db.execute(
            "SELECT DISTINCT season,season_type FROM nba_api_requests WHERE season<='2025-26'")
            if (not seasons or s in seasons) and (not season_types or t in season_types)]
        # The annual combine is archived in the regular season. Activate it before its postseason.
        for scope in sorted(scopes, key=lambda item: (item[0], item[1] != 'regular')):
            stamp = now_iso()
            warnings.extend(activate(db, *scope, plans))
            db.execute("DELETE FROM nba_api_metric_values WHERE season=? AND season_type=?", scope)
            db.execute("DELETE FROM nba_api_metric_inputs WHERE season=? AND season_type=?", scope)
            bases = {r["player_id"]: json.loads(r["payload_json"]) for r in db.execute(
                """SELECT * FROM nba_api_facts WHERE season=? AND season_type=?
                   AND endpoint_key='league_player_stats' AND variant_key='base'""", scope)}

            def write(row, result):
                nonlocal inserted
                ep, pid = row["endpoint_key"], row["player_id"]
                is_chart = ep == "shot_chart"
                if not result:
                    return
                keys.update(result)
                players.add(pid)
                inserted += len(result)
                db.executemany("""INSERT INTO nba_api_metric_values VALUES
                    (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
                    (*scope, pid, row["player_name"], "" if is_chart else row["team_id"],
                     "" if is_chart else row["team_abbreviation"], metric, val,
                     row["endpoint_class"], row["dataset"], "fga" if is_chart else row["variant_key"],
                     "direct_estimate" if ep == "estimated_metrics" else
                     "transparent_derived" if metric in ("stl_pct","blk_pct","adjusted_assist_ratio","assisted_ppg","unassisted_ppg")
                     else "source_or_derived",
                     f"v3/{ep}/{metric}", priorities.get(metric, len(recipes)), row["request_id"], stamp)
                    for metric, val in result.items()))

            for row in db.execute("""SELECT * FROM nba_api_facts WHERE season=? AND season_type=?
                                     AND grain='player_season'""", scope):
                write(row, values(row["endpoint_key"], row["variant_key"], json.loads(row["payload_json"]),
                                  bases.get(row["player_id"], {})))
            for row, result in cross_source_metrics(db, scope, bases):
                write(row, result)
            for row, result in related_metrics(db, scope, bases):
                write(row, result)
            shots = db.execute("""SELECT * FROM nba_api_facts WHERE season=? AND season_type=?
                                  AND grain='shot'""", scope)
            for row, result in shot_metrics(shots, bases):
                write(row, result)
            # Keep every contributing request for combined measures, including traded players.
            db.execute("""INSERT OR IGNORE INTO nba_api_metric_inputs
                SELECT season,season_type,player_id,metric_key,request_id FROM nba_api_metric_values
                WHERE season=? AND season_type=?""", scope)
            for endpoint, variant, condition in (
                ("league_player_stats","base","metric_key IN ('stl_pct','blk_pct','assisted_ppg','unassisted_ppg',"
                 "'adjusted_assist_ratio','catch_shoot_three_frequency','pull_up_three_frequency') OR source_endpoint='ShotChartDetail'"),
                ("league_player_stats","advanced","metric_key='adjusted_assist_ratio'"),
            ):
                db.execute("""INSERT OR IGNORE INTO nba_api_metric_inputs
                    SELECT m.season,m.season_type,m.player_id,m.metric_key,a.request_id
                    FROM nba_api_metric_values m JOIN nba_api_active a USING(season,season_type)
                    WHERE m.season=? AND m.season_type=? AND a.endpoint_key=? AND a.variant_key=?
                    AND (""" + condition + ")", (*scope, endpoint, variant))
            db.execute("""WITH shot_sources AS (
                    SELECT DISTINCT r.player_id,r.request_id FROM nba_api_facts r
                    WHERE season=? AND season_type=? AND grain='shot')
                INSERT OR IGNORE INTO nba_api_metric_inputs
                SELECT m.season,m.season_type,m.player_id,m.metric_key,s.request_id
                  FROM nba_api_metric_values m JOIN shot_sources s USING(player_id)
                 WHERE m.season=? AND m.season_type=? AND source_endpoint='ShotChartDetail'""", (*scope,*scope))
            db.commit()
    return {"database": str(db_path), "scopes": len(scopes), "materialized_rows": inserted,
            "distinct_metrics": len(keys), "distinct_players": len(players), "warnings": warnings}


def status(db_path: Path) -> dict[str, Any]:
    if not db_path.exists():
        return {"database": str(db_path), "exists": False, "ready": False}
    with closing(connect(db_path)) as db:
        init_db(db)
        latest = db.execute(
            "SELECT * FROM nba_api_collection_runs ORDER BY started_at DESC LIMIT 1"
        ).fetchone()
        counts = {
            "runs": int(
                db.execute("SELECT COUNT(*) FROM nba_api_collection_runs").fetchone()[0]
            ),
            "requests": int(
                db.execute("SELECT COUNT(*) FROM nba_api_requests").fetchone()[0]
            ),
            "successful_requests": int(
                db.execute(
                    "SELECT COUNT(*) FROM nba_api_requests WHERE status='success'"
                ).fetchone()[0]
            ),
            "failed_requests": int(
                db.execute(
                    "SELECT COUNT(*) FROM nba_api_requests WHERE status='failure'"
                ).fetchone()[0]
            ),
            "raw_rows": int(
                db.execute("SELECT COUNT(*) FROM nba_api_raw_rows").fetchone()[0]
            ),
            "metric_rows": int(
                db.execute("SELECT COUNT(*) FROM nba_api_metric_values").fetchone()[0]
            ),
            "metrics": int(
                db.execute(
                    "SELECT COUNT(DISTINCT metric_key) FROM nba_api_metric_values"
                ).fetchone()[0]
            ),
            "players": int(
                db.execute(
                    "SELECT COUNT(DISTINCT player_id) FROM nba_api_metric_values"
                ).fetchone()[0]
            ),
        }
        coverage = [
            dict(row)
            for row in db.execute(
                """
                SELECT season,season_type,COUNT(DISTINCT endpoint_key) AS endpoints,
                       COUNT(DISTINCT player_id) AS players,COUNT(*) AS raw_rows
                FROM nba_api_raw_rows
                GROUP BY season,season_type
                ORDER BY season DESC,season_type
                """
            ).fetchall()
        ]
    return {
        "database": str(db_path),
        "exists": True,
        "ready": counts["metric_rows"] > 0,
        "latest_run": dict(latest) if latest else None,
        "counts": counts,
        "coverage": coverage,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--plan", type=Path, default=DEFAULT_PLAN)
    parser.add_argument("--recipes", type=Path, default=DEFAULT_RECIPES)
    parser.add_argument("--season", action="append", default=[])
    parser.add_argument("--from-season", default="")
    parser.add_argument("--to-season", default="")
    parser.add_argument(
        "--season-type",
        choices=("regular", "playoffs", "both"),
        default="both",
    )
    parser.add_argument("--endpoint", action="append", default=[])
    parser.add_argument("--include-disabled", action="store_true")
    parser.add_argument("--delay", type=float, default=6.0)
    parser.add_argument("--retries", type=int, choices=[0], default=0)
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument("--full-lineups", action="store_true")
    parser.add_argument("--replace-scope", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--materialize-only", action="store_true")
    parser.add_argument("--status", action="store_true")
    args = parser.parse_args()

    if args.status:
        print(json.dumps(status(args.db), indent=2, sort_keys=True))
        return 0

    plan_version, expected_version, plans = load_plan(args.plan)
    selected = set(args.endpoint)
    seasons = list(dict.fromkeys(args.season))
    if args.from_season or args.to_season:
        if not args.from_season or not args.to_season:
            parser.error("--from-season and --to-season must be supplied together")
        seasons.extend(season_range(args.from_season, args.to_season))
    seasons = list(dict.fromkeys(seasons or ["2025-26"]))
    season_types = (
        ["regular", "playoffs"]
        if args.season_type == "both"
        else [args.season_type]
    )

    if selected - {p.key for p in plans if p.enabled or args.include_disabled}:
        parser.error("Unknown or disabled endpoint")
    for season in seasons:
        season_start(season)
    if package_version() != expected_version:
        parser.error(f"Use bash scripts/collect_nba_api_modern_stats.sh to run with nba_api {expected_version}")
    if args.dry_run:
        runs = [dict(season=s, season_type=t, **dry_run_plan(
            plans, selected, args.include_disabled, s, t, args.timeout))
            for s in seasons for t in season_types]
        report = {"package_version": package_version(), "scopes": runs,
                  "errors": sum(r["errors"] for r in runs),
                  "requests": sum(len(e.get("variants", [])) for r in runs for e in r["endpoints"])}
        report["expected_package_version"] = expected_version
        report["plan_version"] = plan_version
        print(json.dumps(report, indent=2, sort_keys=True, default=str))
        if args.check and report["errors"]:
            return 1
        return 0

    if not args.materialize_only:
        result = collect(
            args.db,
            plan_version,
            plans,
            seasons,
            season_types,
            selected,
            args.include_disabled,
            max(args.delay, 6.0),
            max(args.retries, 0),
            max(args.timeout, 1.0),
            args.replace_scope, args.full_lineups,
        )
        print(json.dumps(result, indent=2, sort_keys=True))

    failed = not args.materialize_only and (result["failures"] or result["blocked"])
    result = materialize(args.db, args.recipes, seasons, season_types, plans)
    print(json.dumps(result, indent=2, sort_keys=True))
    return int(bool(failed or result["warnings"]))


if __name__ == "__main__":
    sys.exit(main())
