"""Next-gameweek squad: my current picks plus the transfers I've already made.

FPL's public API only shows a manager's picks for gameweeks that have started,
and it hides transfers for the next gameweek until its deadline passes. So
after I make a transfer mid-gameweek, every "next gameweek" tool (captain
picker, Starting XI decider, transfer suggester) would still look at the old
squad until the deadline.

This module fixes that with a small file I save in the repo:

    data/manual/planned/<anything>.json
    {
      "gameweek": 15,
      "saved_at": "2026-12-06T00:10:00Z",
      "transfers": [{"out": "Rogers", "in": "Barnes"}]
    }

`out` / `in` can be FPL player ids or names (web name, e.g. "Barnes"; add the
team if the name is shared: "Barnes (NEW)"). The dashboard's "Edit squad"
button writes this file for me. Only the newest file is used, and only while
its gameweek is still the next one: after the deadline FPL's own picks
already include the transfers, so old files are ignored automatically.

Transfers FPL already shows for the next gameweek (entry/{id}/transfers/) are
applied too, so nothing is lost if FPL starts publishing them earlier.
"""
from __future__ import annotations

import copy
import json
import unicodedata
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
PLANNED_DIR = ROOT / "data" / "manual" / "planned"
MAX_PER_CLUB = 3


# ---- reading the file ----------------------------------------------------------

def load_latest(planned_dir: Path = PLANNED_DIR) -> dict | None:
    """The newest planned-transfers file (by saved_at, then file name), or None."""
    if not planned_dir.exists():
        return None
    plans = []
    for path in sorted(planned_dir.glob("*.json")):
        try:
            plan = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"Planned transfers: can't read {path.name} ({exc}); skipped")
            continue
        if isinstance(plan, dict):
            plan["_file"] = path.name
            plans.append(plan)
    if not plans:
        return None
    return max(plans, key=lambda p: (str(p.get("saved_at") or ""), p["_file"]))


def _norm(text) -> str:
    text = unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode()
    return " ".join(text.lower().replace(".", " ").split())


def resolve(ref, bootstrap: dict) -> int | None:
    """Player id from an id or a name like 'Barnes' / 'Barnes (NEW)'."""
    if ref is None or ref == "":
        return None
    elements = bootstrap["elements"]
    ids = {e["id"] for e in elements}
    if isinstance(ref, int) or str(ref).strip().isdigit():
        pid = int(ref)
        return pid if pid in ids else None
    text = str(ref).strip()
    team = None
    if text.endswith(")") and "(" in text:
        text, team = text[:-1].split("(", 1)
        team = _norm(team)
    short = {t["id"]: _norm(t["short_name"]) for t in bootstrap["teams"]}
    names = {t["id"]: _norm(t["name"]) for t in bootstrap["teams"]}
    want = _norm(text)

    def team_ok(e):
        return team is None or team in (short[e["team"]], names[e["team"]])

    for key in ("web_name", "full"):
        hits = [e for e in elements if team_ok(e) and _norm(
            e["web_name"] if key == "web_name" else f"{e['first_name']} {e['second_name']}") == want]
        if len(hits) == 1:
            return hits[0]["id"]
        if len(hits) > 1:  # ambiguous: prefer the most-owned one
            return max(hits, key=lambda e: float(e.get("selected_by_percent") or 0))["id"]
    return None


# ---- applying transfers ----------------------------------------------------------

def _selling_prices(entry_picks: dict, entry_transfers: list, bootstrap: dict) -> dict:
    from .transfers import selling_prices
    return selling_prices(entry_picks, entry_transfers, bootstrap)


def apply_transfers(entry_picks: dict, moves: list[tuple[int, int, str]], bootstrap: dict,
                    entry_transfers: list | None = None) -> tuple[dict, list[dict], list[str]]:
    """Apply (out_id, in_id, source) moves to a copy of a picks payload.

    The new player takes the old one's slot (so a starter's replacement
    starts). Bank changes by the selling price minus the buying price.
    Returns (new picks payload, applied moves, notes about skipped moves).
    """
    elements = {e["id"]: e for e in bootstrap["elements"]}
    short = {t["id"]: t["short_name"] for t in bootstrap["teams"]}
    sell = _selling_prices(entry_picks, entry_transfers or [], bootstrap)
    picks = copy.deepcopy(entry_picks)
    hist = picks.setdefault("entry_history", {})
    bank = hist.get("bank", 0)
    applied, notes = [], []

    def name(pid):
        e = elements.get(pid)
        return f"{e['web_name']} ({short.get(e['team'], '?')})" if e else f"player {pid}"

    for out_id, in_id, source in moves:
        squad = {pk["element"]: pk for pk in picks["picks"]}
        if out_id not in squad and in_id in squad:
            continue  # already in the squad (FPL caught up, or listed twice)
        if out_id not in squad:
            notes.append(f"{name(out_id)} isn't in my squad, so {name(out_id)} -> {name(in_id)} was skipped")
            continue
        if in_id in squad or in_id not in elements:
            notes.append(f"{name(in_id)} is already in my squad (or unknown); skipped")
            continue
        if elements[out_id]["element_type"] != elements[in_id]["element_type"]:
            notes.append(f"{name(out_id)} -> {name(in_id)} skipped: different positions")
            continue
        club = sum(1 for pid in squad if pid != out_id
                   and elements.get(pid, {}).get("team") == elements[in_id]["team"])
        if club >= MAX_PER_CLUB:
            notes.append(f"{name(out_id)} -> {name(in_id)} skipped: already 3 from that club")
            continue
        out_price = round(sell.get(out_id, elements[out_id]["now_cost"] / 10) * 10)
        in_price = elements[in_id]["now_cost"]
        squad[out_id]["element"] = in_id
        bank += out_price - in_price
        sell[in_id] = in_price / 10
        applied.append({"out_id": out_id, "out_name": name(out_id), "in_id": in_id,
                        "in_name": name(in_id), "sell_m": out_price / 10,
                        "buy_m": in_price / 10, "source": source})
    hist["bank"] = bank
    if bank < 0:
        notes.append(f"Bank would be £{bank / 10:.1f}m: these transfers cost more than I have")
    return picks, applied, notes


def next_squad(raw: dict, next_gw: int | None, planned_dir: Path = PLANNED_DIR) -> dict:
    """My squad for the next gameweek and what was applied to get there.

    Returns {"picks": picks payload, "gameweek", "applied", "notes", "plan_file"}.
    With nothing to apply, "picks" is the current gameweek's picks unchanged.
    """
    base = raw["entry_picks"]
    bootstrap = raw["bootstrap"]
    current = int(raw.get("current_event") or 0)
    moves: list[tuple[int, int, str]] = []
    notes: list[str] = []

    # 1. transfers FPL already publishes for the next gameweek
    if next_gw is not None and next_gw > current:
        for t in sorted(raw.get("entry_transfers") or [], key=lambda t: t.get("time") or ""):
            if t.get("event") == next_gw:
                moves.append((t["element_out"], t["element_in"], "FPL"))

    # 2. my saved file
    plan = load_latest(planned_dir)
    plan_file = None
    if plan is not None:
        gw = plan.get("gameweek")
        if next_gw is None or gw is None or int(gw) != int(next_gw):
            print(f"Planned transfers: {plan['_file']} is for GW{gw}, next is GW{next_gw}; ignored")
        else:
            plan_file = plan["_file"]
            for t in plan.get("transfers") or []:
                out_id, in_id = resolve(t.get("out"), bootstrap), resolve(t.get("in"), bootstrap)
                if out_id is None or in_id is None:
                    notes.append(f"Couldn't find player '{t.get('out') if out_id is None else t.get('in')}'"
                                 f" in {plan_file}; that transfer was skipped")
                    continue
                moves.append((out_id, in_id, "saved"))

    picks, applied, more = apply_transfers(base, moves, bootstrap, raw.get("entry_transfers"))
    notes += more
    for n in notes:
        print(f"Planned transfers: {n}")
    if applied:
        print("Planned transfers applied for GW%s: %s" % (
            next_gw, "; ".join(f"{a['out_name']} -> {a['in_name']}" for a in applied)))
    return {"picks": picks, "gameweek": next_gw, "applied": applied, "notes": notes,
            "plan_file": plan_file}


# ---- dashboard section -------------------------------------------------------------

def dashboard_section(raw: dict, nxt: dict, players: pd.DataFrame, free_transfers: int | None
                      ) -> dict:
    """Everything the dashboard's editable pitch needs: every player's expected
    points for the next gameweek (so I can try any transfer in the browser),
    my base squad (current picks) and the squad after saved transfers."""
    from . import captain, powerbi

    next_gw = nxt["gameweek"]
    if next_gw is None or "event_live" not in raw:
        return {}
    bootstrap = raw["bootstrap"]
    tables = {
        "fact_player_gw": powerbi.build_fact_player_gw(raw["event_live"]),
        "fact_team_fixture": powerbi.build_fact_team_fixture(raw["fixtures"]),
        "dim_player": powerbi.build_dim_player(bootstrap),
        "dim_team": powerbi.build_dim_team(bootstrap),
    }
    scored = captain.score_players(
        tables["fact_player_gw"], tables["fact_team_fixture"], tables["dim_player"],
        tables["dim_team"], next_gw, availability=captain.availability_from_players(players))
    # players with no minutes yet are missing from the scores: add them at 0
    allp = tables["dim_player"][["player_id", "web_name", "team_id", "position", "price_m", "status"]]
    scored = allp.merge(scored[["player_id", "expected_points", "fixtures"]], on="player_id",
                        how="left").fillna({"expected_points": 0.0, "fixtures": ""})
    short = tables["dim_team"].set_index("team_id")["short_name"]
    scored["team"] = scored["team_id"].map(short)
    base = raw["entry_picks"]
    sell = _selling_prices(base, raw.get("entry_transfers") or [], bootstrap)
    pool = [
        {"id": int(r.player_id), "name": r.web_name, "team": r.team, "pos": r.position,
         "price": float(r.price_m), "xp": float(r.expected_points), "fix": r.fixtures,
         "status": r.status}
        for r in scored.itertuples()
    ]
    return {
        "gameweek": next_gw,
        "current_gameweek": int(raw.get("current_event") or 0),
        "base_ids": [pk["element"] for pk in sorted(base["picks"], key=lambda p: p["position"])],
        "squad_ids": [pk["element"] for pk in sorted(nxt["picks"]["picks"],
                                                      key=lambda p: p["position"])],
        "base_bank_m": base.get("entry_history", {}).get("bank", 0) / 10,
        "bank_m": nxt["picks"].get("entry_history", {}).get("bank", 0) / 10,
        "sell_m": {str(k): v for k, v in sell.items()},
        "free_transfers": free_transfers,
        "applied": nxt["applied"],
        "notes": nxt["notes"],
        "plan_file": nxt["plan_file"],
        "pool": pool,
    }
