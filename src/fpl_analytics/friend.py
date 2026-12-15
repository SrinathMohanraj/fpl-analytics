"""Player projections for the friend page (dashboard/friend/).

The friend page lets anyone type an FPL team ID and see a captain pick, a
starting XI and transfer ideas for *their* team. Their team is read in their
own browser (through a public relay, because browsers can't call the FPL site
directly) and is never sent to or saved in this repo.

What the page needs from the daily pipeline is the same player model the
captain picker uses, for every player, so it can score any squad. That's what
this module writes: dashboard/data/player_projections.json. It holds only
public player data (names, prices, expected points), nothing about my team.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from . import captain, powerbi, transfers

OUT_NAME = "player_projections.json"


def build(tables: dict, bootstrap: dict, next_gw: int | None,
          horizon: list[int], availability: dict | None) -> dict:
    """Projections for every player over `horizon`, plus captain reasons for next_gw."""
    elements = {e["id"]: e for e in bootstrap.get("elements", [])}
    teams = tables["dim_team"].set_index("team_id")["short_name"].to_dict()
    players = tables["dim_player"].set_index("player_id")

    rows = []
    if horizon:
        proj = transfers.project_points(tables, horizon, availability).set_index("player_id")
        nxt = captain.score_players(tables["fact_player_gw"], tables["fact_team_fixture"],
                                    tables["dim_player"], tables["dim_team"], horizon[0],
                                    availability=availability).set_index("player_id")
        for pid, r in proj.iterrows():
            e = elements.get(pid, {})
            n = nxt.loc[pid] if pid in nxt.index else None
            rows.append({
                "id": int(pid),
                "name": r["web_name"],
                "team": teams.get(r["team_id"], ""),
                "team_id": int(r["team_id"]),
                "pos": r["position"],
                "price": float(players.loc[pid, "price_m"]) if pid in players.index else None,
                "cost_change_start": int(e.get("cost_change_start", 0) or 0),
                "selected": float(players.loc[pid, "selected_by_percent"] or 0)
                if pid in players.index else 0.0,
                "status": e.get("status", players.loc[pid, "status"] if pid in players.index else "a"),
                "news": e.get("news", "") or "",
                "availability": round(float(r["availability"]), 2),
                "season_ppg": round(float(r["season_ppg"]), 2),
                "form": round(float(r["form"]), 2),
                "fixtures": r["fixtures"],
                "xp": [round(float(r[f"xp_gw{g}"]), 2) for g in horizon],
                "reason": captain._reason(n) if n is not None else "",
            })
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "next_gameweek": next_gw,
        "horizon": horizon,
        "teams": {int(k): v for k, v in teams.items()},
        "players": rows,
    }


def horizon_for(bootstrap: dict, next_gw: int | None) -> list[int]:
    gws = sorted({e["id"] for e in bootstrap["events"]})
    return [g for g in gws if next_gw is not None and next_gw <= g < next_gw + transfers.HORIZON]


def pipeline_step(raw: dict, out_dir: Path) -> dict:
    """Write player_projections.json from the raw API data the pipeline fetched."""
    if "event_live" not in raw:
        return {}
    bootstrap = raw["bootstrap"]
    tables = {
        "fact_player_gw": powerbi.build_fact_player_gw(raw["event_live"]),
        "fact_team_fixture": powerbi.build_fact_team_fixture(raw["fixtures"]),
        "dim_player": powerbi.build_dim_player(bootstrap),
        "dim_team": powerbi.build_dim_team(bootstrap),
    }
    next_gw = captain.next_gameweek(bootstrap)
    payload = build(tables, bootstrap, next_gw, horizon_for(bootstrap, next_gw),
                    transfers.availability_from_bootstrap(bootstrap))
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / OUT_NAME).write_text(json.dumps(payload, separators=(",", ":"), default=str))
    return payload


def run_offline(powerbi_dir: Path, out_dir: Path) -> dict:
    """Same file from the saved data/powerbi CSVs (no prices history or news)."""
    names = ["fact_player_gw", "fact_team_fixture", "dim_player", "dim_team", "dim_gameweek"]
    tables = {n: pd.read_csv(powerbi_dir / f"{n}.csv") for n in names}
    gws = tables["dim_gameweek"]
    unfinished = gws[~gws["finished"].astype(bool)]["gameweek"]
    next_gw = int(unfinished.min()) if len(unfinished) else None
    bootstrap = {"events": [{"id": int(g)} for g in gws["gameweek"]], "elements": []}
    p = tables["dim_player"]
    availability = dict(zip(p["player_id"], p["status"].map(captain.STATUS_AVAILABILITY).fillna(1.0)))
    payload = build(tables, bootstrap, next_gw, horizon_for(bootstrap, next_gw), availability)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / OUT_NAME).write_text(json.dumps(payload, separators=(",", ":"), default=str))
    return payload


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[2]
    out = run_offline(root / "data" / "powerbi", root / "dashboard" / "data")
    print(f"{len(out['players'])} players, GW{out['next_gameweek']} horizon {out['horizon']}")
