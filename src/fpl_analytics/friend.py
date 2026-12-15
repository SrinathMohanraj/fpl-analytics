"""Shared data for the friend page (dashboard/friend/).

The friend page lets anyone type an FPL team ID and get the same dashboard I
have (captain picker, Starting XI, transfers, top-10k planner, rivals,
charts) for *their* team. Their team is read in their own browser (through a
public relay, because browsers can't call the FPL site directly) and is never
sent to or saved in this repo.

The parts that don't depend on whose team it is are computed here, once a
day, by the same Python code my dashboard uses, so the numbers match:

- every player's expected points (captain picker model) for each past
  gameweek (for the backtests) and the next HORIZON gameweeks, with the
  details the reasons need for the next one
- every player's real points and minutes per gameweek
- value picks, differentials and injury watch
- the top-10k sample: ownership, transfers, the planner's simulation

Anything about my own team (picks, "i own", my multiplier, exposure) is left
out: the page works those out for the visitor's team.

Output: dashboard/data/friend_shared.json
"""
from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from . import captain, powerbi, transfers

OUT_NAME = "friend_shared.json"
FIRST_BACKTEST_GW = 3
DETAIL_COLS = ["expected_points", "form", "season_ppg", "threat", "minutes_security",
               "fixture_factor", "n_fixtures", "fdr", "fixtures", "availability", "xg", "xa"]
MY_FIELDS = {"i_own", "my_multiplier", "exposure", "exposure_pts", "haul_risk_ranks",
             "haul_cost_ranks"}


def _num(x, nd=3):
    if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))):
        return None
    return round(float(x), nd)


def _strip(rows: list[dict]) -> list[dict]:
    """Drop my-team fields from table rows; the page fills them for the visitor."""
    return [{k: v for k, v in r.items() if k not in MY_FIELDS} for r in rows]


def _tables(raw: dict) -> dict:
    bootstrap = raw["bootstrap"]
    return {
        "fact_player_gw": powerbi.build_fact_player_gw(raw["event_live"]),
        "fact_team_fixture": powerbi.build_fact_team_fixture(raw["fixtures"]),
        "dim_player": powerbi.build_dim_player(bootstrap),
        "dim_team": powerbi.build_dim_team(bootstrap),
    }


def build(raw: dict, common: dict | None = None, top10k: dict | None = None) -> dict:
    bootstrap = raw["bootstrap"]
    tables = _tables(raw)
    next_gw = captain.next_gameweek(bootstrap)
    gws = sorted({e["id"] for e in bootstrap["events"]})
    horizon = [g for g in gws if next_gw is not None and next_gw <= g < next_gw + transfers.HORIZON]
    availability = transfers.availability_from_bootstrap(bootstrap)
    pgw = tables["fact_player_gw"]
    ids = [int(e["id"]) for e in bootstrap["elements"]]

    def scores(gw, avail):
        df = captain.score_players(pgw, tables["fact_team_fixture"], tables["dim_player"],
                                   tables["dim_team"], gw, player_ids=ids, availability=avail)
        return df.set_index("player_id")

    # past gameweeks: as the backtests see them (no injury flags, data before gw)
    played = sorted(int(g) for g in pgw["gameweek"].unique())
    past = {}
    for gw in played:
        if gw < FIRST_BACKTEST_GW:
            continue
        df = scores(gw, None)
        past[str(gw)] = {"xp": [_num(df.at[i, "expected_points"], 2) for i in ids],
                         "ppg": [_num(df.at[i, "season_ppg"], 2) for i in ids]}
    # next gameweeks: with FPL's injury flags (what the pickers use)
    ahead = {}
    for k, gw in enumerate(horizon):
        df = scores(gw, availability)
        if k == 0:
            ahead[str(gw)] = {c: [(_num(df.at[i, c], 3) if c != "fixtures" else df.at[i, c])
                                  for i in ids] for c in DETAIL_COLS}
        else:
            ahead[str(gw)] = {"expected_points": [_num(df.at[i, "expected_points"], 2) for i in ids],
                              "fixtures": [df.at[i, "fixtures"] for i in ids]}

    # real points and minutes per gameweek (summed over doubles)
    live = {}
    for gw, grp in pgw.groupby("gameweek"):
        g = grp.groupby("player_id")[["total_points", "minutes"]].sum()
        live[str(int(gw))] = {"pts": [int(g.at[i, "total_points"]) if i in g.index else 0 for i in ids],
                              "min": [int(g.at[i, "minutes"]) if i in g.index else 0 for i in ids]}

    teams = [{"id": t["id"], "name": t["name"], "short": t["short_name"]} for t in bootstrap["teams"]]
    players = {
        "id": ids,
        "web_name": [e["web_name"] for e in bootstrap["elements"]],
        "first_name": [e.get("first_name", "") for e in bootstrap["elements"]],
        "second_name": [e.get("second_name", "") for e in bootstrap["elements"]],
        "team": [e["team"] for e in bootstrap["elements"]],
        "element_type": [e["element_type"] for e in bootstrap["elements"]],
        "now_cost": [e["now_cost"] for e in bootstrap["elements"]],
        "cost_change_start": [e.get("cost_change_start", 0) for e in bootstrap["elements"]],
        "status": [e.get("status", "a") for e in bootstrap["elements"]],
        "chance_of_playing_next_round": [e.get("chance_of_playing_next_round") for e in bootstrap["elements"]],
        "selected_by_percent": [float(e.get("selected_by_percent") or 0) for e in bootstrap["elements"]],
        "total_points": [e.get("total_points", 0) for e in bootstrap["elements"]],
        "transfers_in_event": [e.get("transfers_in_event", 0) for e in bootstrap["elements"]],
        "transfers_out_event": [e.get("transfers_out_event", 0) for e in bootstrap["elements"]],
    }
    events = [{"id": e["id"], "deadline_time": e.get("deadline_time"), "finished": bool(e.get("finished")),
               "is_current": bool(e.get("is_current")), "is_next": bool(e.get("is_next"))}
              for e in bootstrap["events"]]
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "current_event": int(raw.get("current_event") or 0),
        "next_gameweek": next_gw,
        "horizon": horizon,
        "events": events,
        "teams": teams,
        "players": players,
        "past": past,
        "ahead": ahead,
        "live": live,
        "common": common or {},
        "top10k": top10k,
    }


def top10k_section(sample: dict, own: pd.DataFrame, proj: pd.DataFrame | None,
                   planner_shared: dict | None) -> dict:
    """The general part of the transfer suggester + planner (no team of mine)."""
    cols = [c for c in transfers.OWNERSHIP_COLUMNS if c not in MY_FIELDS]
    sampled = own[own["sample_size"] > 0] if not own.empty else own
    # rows for players only I own have 0 owners: leave them out
    sampled = sampled[sampled["owners"] > 0] if not sampled.empty else sampled
    return {
        "sample_gameweek": int(sample["gameweek"]),
        "sample_size": int(own["sample_size"].max()) if not own.empty else 0,
        "top_n": transfers.TOP_N,
        "haul_points": transfers.HAUL_POINTS,
        "ownership": json.loads(sampled[cols].to_json(orient="records")) if not sampled.empty else [],
        "planner": planner_shared,
    }


def planner_shared(sim: pd.DataFrame, states_summary: list[dict], pairs: list[dict],
                   gw_trend: dict, daily_trend: dict, swings: pd.DataFrame, method: dict) -> dict:
    n = int(sim.attrs.get("n", 0)) if sim is not None else 0
    return {
        "method": method,
        "n": n,
        "sim": json.loads(sim.to_json(orient="records")) if sim is not None and not sim.empty else [],
        "summary": states_summary,
        "predicted_pairs": pairs,
        "gw_trend": {**gw_trend, "risers": _strip(gw_trend.get("risers", [])),
                     "fallers": _strip(gw_trend.get("fallers", []))},
        "daily_trend": daily_trend,
        "fixture_swings": _strip(json.loads(swings.to_json(orient="records"))) if not swings.empty else [],
    }


def pipeline_step(raw: dict, out_dir: Path) -> dict:
    """Write friend_shared.json from the raw API data the pipeline fetched."""
    if "event_live" not in raw:
        return {}
    payload = build(raw, raw.get("_friend_common"), raw.get("_friend_top10k"))
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / OUT_NAME).write_text(json.dumps(payload, separators=(",", ":"), default=str))
    return payload
