"""Top-10k planner: how the top 10k are moving, their projected EO, and their likely plans.

Built on the same 400-manager top-10k sample as transfers.py. Three parts:

1. Trend tracker
   - Top 10k, gameweek to gameweek: ownership now vs the last gameweek on file
     (fact_top10k_ownership keeps one snapshot per gameweek).
   - Everyone, day by day: FPL's own transfers_in_event / transfers_out_event
     saved every daily run (fact_fpl_transfers_daily). FPL hides each
     manager's moves until the deadline passes, so day by day before a deadline
     only the all-manager numbers are visible, not the top 10k's.

2. Projected EO (xEO) at the next deadline
   A simulation of the sample. For each sampled manager:
     a) their likely transfers (part 3c) are applied to their squad,
     b) they pick their best XI by expected points for the next gameweek,
     c) they captain one of their XI, more likely the higher his expected
        points (a softmax, so a 9-pointer beats a 7-pointer but not always).
   xEO = average over managers of (in their XI) x (1 + chance he's captain).
   Against my own best XI and the picker's captain, that gives my exposure:
   (my multiplier - xEO) x expected points = points I expect to gain (+) or
   lose (-) on the top 10k from that player, and what a haul would cost.

3. Inferred plans (a model, not what anyone has said they'll do)
   a) Fixture swings: each club's average difficulty over the next 3
      gameweeks vs the 3 after; blanks and doubles counted. Clubs turning hard
      are where sales are likely; clubs turning easy are likely targets.
   b) Resources: from each manager's history: free transfers (estimated the
      same way as mine), bank, and which chips they still have this half of
      the season (two of each chip, one per half).
   c) Likely moves: with 1 free transfer a manager moves only if the best swap
      gains at least ROLL_THRESHOLD expected points over the next 3 gameweeks
      (otherwise they roll); with 2+ they make up to 2 moves; injured starters
      are sold first. Swaps follow the same rules as mine (same position,
      budget, 3 per club).

Outputs (data/powerbi/):
    fact_fpl_transfers_daily.csv     one row per player per day (busy players)
    fact_top10k_xeo.csv               one row per player per next gameweek
    fact_fixture_swing.csv            one row per club
    fact_top10k_plan_summary.csv      key numbers (chips left, free transfers, bank)
and a "planner" section in transfers.json for the dashboard.
"""
from __future__ import annotations

import math
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from . import powerbi

SWING_WINDOW = 3          # gameweeks compared: next 3 vs the 3 after
ROLL_THRESHOLD = 2.0      # 1 FT: move only if the swap gains this much over the horizon
MULTI_THRESHOLD = 1.0     # 2+ FT: a second move needs this much
CAPTAIN_TEMPERATURE = 1.5  # softmax spread for captain choice (expected points)
HALF_SEASON_GW = 19       # chips reset after this gameweek (one of each per half)
CHIPS = {"wildcard": "Wildcard", "freehit": "Free Hit", "bboost": "Bench Boost", "3xc": "Triple Captain"}
DAILY_MIN_OWNERSHIP = 1.0  # % owned overall, or ...
DAILY_MIN_NET = 2000       # ... net transfers, to be kept in the daily table

DAILY_COLUMNS = ["snapshot_date", "gameweek", "player_id", "web_name", "team", "position",
                 "transfers_in_event", "transfers_out_event", "net_transfers", "selected_by_percent"]
XEO_COLUMNS = ["gameweek", "player_id", "web_name", "team", "position", "price_m", "xp_next",
               "own_now", "eo_now", "predicted_in", "predicted_out", "xown", "xstart",
               "xcaptain", "xeo", "fpl_net_this_week", "my_multiplier", "exposure_pts",
               "haul_risk_ranks", "i_own"]
SWING_COLUMNS = ["team_id", "team", "fdr_next", "fdr_after", "swing", "fixtures_next",
                 "fixtures_after", "outlook", "top10k_assets_per_manager", "i_own"]
SUMMARY_COLUMNS = ["metric", "value", "label"]


def _half(gw: int) -> int:
    return 1 if gw <= HALF_SEASON_GW else 2


# ---- 1. trends ---------------------------------------------------------------

def record_daily_fpl_transfers(bootstrap: dict, next_gw: int | None, path: Path,
                               today: str | None = None) -> pd.DataFrame:
    """Append today's FPL-wide transfer counts (replacing today's rows on a re-run)."""
    today = today or datetime.now(timezone.utc).date().isoformat()
    teams = {t["id"]: t["short_name"] for t in bootstrap["teams"]}
    rows = []
    for e in bootstrap["elements"]:
        t_in, t_out = e.get("transfers_in_event", 0), e.get("transfers_out_event", 0)
        sel = float(e.get("selected_by_percent") or 0)
        if sel < DAILY_MIN_OWNERSHIP and abs(t_in - t_out) < DAILY_MIN_NET:
            continue
        rows.append({"snapshot_date": today, "gameweek": next_gw, "player_id": e["id"],
                     "web_name": e["web_name"], "team": teams.get(e["team"], ""),
                     "position": powerbi.POSITION_MAP.get(e.get("element_type"), ""),
                     "transfers_in_event": t_in, "transfers_out_event": t_out,
                     "net_transfers": t_in - t_out, "selected_by_percent": sel})
    new = pd.DataFrame(rows, columns=DAILY_COLUMNS)
    if path.exists() and path.stat().st_size > 0:
        old = pd.read_csv(path, dtype={"snapshot_date": str})
        old = old[old["snapshot_date"] != today]
        if not old.empty:
            new = pd.concat([old, new], ignore_index=True)
    new = new.sort_values(["snapshot_date", "net_transfers"], ascending=[True, False])
    path.parent.mkdir(parents=True, exist_ok=True)
    new[DAILY_COLUMNS].to_csv(path, index=False, encoding="utf-8")
    return new.reset_index(drop=True)


def daily_trend(daily: pd.DataFrame, next_gw: int | None, n: int = 8) -> dict:
    """Players moving most since the last deadline, with their net count each day."""
    week = daily[daily["gameweek"] == next_gw] if next_gw is not None else daily.iloc[0:0]
    if week.empty:
        return {"dates": [], "risers": [], "fallers": []}
    dates = sorted(week["snapshot_date"].unique())
    latest = week[week["snapshot_date"] == dates[-1]]

    def series(pid):
        s = week[week["player_id"] == pid].set_index("snapshot_date")["net_transfers"]
        return [int(s[d]) if d in s.index else None for d in dates]

    def rows(df):
        return [{"player_id": int(r.player_id), "web_name": r.web_name, "team": r.team,
                 "net": int(r.net_transfers), "by_day": series(r.player_id)}
                for r in df.itertuples()]
    return {"dates": dates,
            "risers": rows(latest.nlargest(n, "net_transfers")),
            "fallers": rows(latest.nsmallest(n, "net_transfers"))}


def gw_trend(history: pd.DataFrame, n: int = 8) -> dict:
    """Top-10k ownership in the latest gameweek on file vs the one before."""
    gws = sorted(history["gameweek"].unique()) if not history.empty else []
    if len(gws) < 2:
        return {"from_gw": None, "to_gw": int(gws[-1]) if gws else None, "risers": [], "fallers": []}
    a, b = gws[-2], gws[-1]
    old = history[history["gameweek"] == a].set_index("player_id")["ownership"]
    new = history[history["gameweek"] == b].set_index(["player_id"])
    df = new[["web_name", "team", "position", "ownership", "i_own"]].copy()
    df["was"] = old.reindex(df.index).fillna(0.0)
    df["change"] = (df["ownership"] - df["was"]).round(4)
    df = df.reset_index()
    cols = ["player_id", "web_name", "team", "position", "was", "ownership", "change", "i_own"]
    return {"from_gw": int(a), "to_gw": int(b),
            "risers": df[df["change"] > 0].nlargest(n, "change")[cols].to_dict(orient="records"),
            "fallers": df[df["change"] < 0].nsmallest(n, "change")[cols].to_dict(orient="records")}


# ---- 3a. fixture swings -------------------------------------------------------

def fixture_swings(fixtures: pd.DataFrame, teams: pd.DataFrame, next_gw: int | None,
                   own: pd.DataFrame, players: pd.DataFrame, my_squad: list[int]) -> pd.DataFrame:
    if next_gw is None:
        return pd.DataFrame(columns=SWING_COLUMNS)
    soon = range(next_gw, next_gw + SWING_WINDOW)
    later = range(next_gw + SWING_WINDOW, next_gw + 2 * SWING_WINDOW)
    team_of = players.set_index("player_id")["team_id"]
    n = int(own["sample_size"].max()) if not own.empty else 0
    owners_by_team = (own.assign(team_id=own["player_id"].map(team_of))
                      .groupby("team_id")["owners"].sum()) if n else pd.Series(dtype=float)
    mine = set(team_of.reindex(my_squad).dropna().astype(int))
    rows = []
    for t in teams.itertuples():
        fx = fixtures[fixtures["team_id"] == t.team_id]
        a, b = fx[fx["gameweek"].isin(soon)], fx[fx["gameweek"].isin(later)]
        # a blank counts as the hardest fixture; average over the window's gameweeks
        fdr_a = (a["difficulty"].fillna(3).sum() + 5 * max(0, SWING_WINDOW - len(a))) / max(SWING_WINDOW, len(a))
        fdr_b = (b["difficulty"].fillna(3).sum() + 5 * max(0, SWING_WINDOW - len(b))) / max(SWING_WINDOW, len(b))
        swing = round(fdr_b - fdr_a, 2)
        outlook = ("Turning hard: sell window" if swing >= 0.67 else
                   "Turning easy: buy window" if swing <= -0.67 else "Steady")
        rows.append({"team_id": t.team_id, "team": t.short_name, "fdr_next": round(fdr_a, 2),
                     "fdr_after": round(fdr_b, 2), "swing": swing, "fixtures_next": len(a),
                     "fixtures_after": len(b), "outlook": outlook,
                     "top10k_assets_per_manager": round(float(owners_by_team.get(t.team_id, 0)) / n, 2) if n else 0.0,
                     "i_own": t.team_id in mine})
    return pd.DataFrame(rows, columns=SWING_COLUMNS).sort_values("swing").reset_index(drop=True)


# ---- 3b. resources ------------------------------------------------------------

def manager_state(eid, picks: dict, history: dict | None, next_gw: int | None,
                  ft_estimate) -> dict:
    """Bank, free transfers and chips left this half for one sampled manager."""
    bank = (picks.get("entry_history") or {}).get("bank", 0) / 10
    if not history:
        return {"entry": eid, "bank": bank, "ft": 1, "chips_left": None}
    half = _half(next_gw or 1)
    used = {c["name"] for c in history.get("chips", []) if _half(c["event"]) == half}
    return {"entry": eid, "bank": bank, "ft": ft_estimate(history, next_gw),
            "chips_left": [c for c in CHIPS if c not in used]}


def plan_summary(states: list[dict]) -> pd.DataFrame:
    n = len(states)
    if not n:
        return pd.DataFrame(columns=SUMMARY_COLUMNS)
    known = [s for s in states if s["chips_left"] is not None]
    rows = [
        ("managers", n, "Top-10k managers in the sample"),
        ("ft_2plus_share", round(sum(s["ft"] >= 2 for s in states) / n, 3), "Have 2+ free transfers"),
        ("ft_avg", round(sum(s["ft"] for s in states) / n, 2), "Average free transfers"),
        ("bank_avg", round(sum(s["bank"] for s in states) / n, 2), "Average money in the bank (£m)"),
        ("bank_1m_share", round(sum(s["bank"] >= 1.0 for s in states) / n, 3), "Have £1.0m+ in the bank"),
    ]
    for chip, label in CHIPS.items():
        if known:
            rows.append((f"{chip}_left_share", round(sum(chip in s["chips_left"] for s in known) / len(known), 3),
                         f"Still have {label} this half"))
    return pd.DataFrame(rows, columns=SUMMARY_COLUMNS)


# ---- 3c + 2. likely moves and xEO ---------------------------------------------

def _pool_by_position(proj: pd.DataFrame, price: dict) -> dict[str, list]:
    """Available players per position, best expected points first."""
    ok = proj[(proj["availability"] > 0.5) & (proj["xp"] > 0)]
    pools = {}
    for pos, grp in ok.sort_values("xp", ascending=False).groupby("position"):
        pools[pos] = [(int(pid), float(r["xp"]), int(r["team_id"]), price.get(pid, 99))
                      for pid, r in grp.iterrows()]
    return pools


def likely_moves(squad: list[int], bank: float, ft: int, sell: dict, proj: pd.DataFrame,
                 pools: dict, price: dict) -> list[tuple[int, int, float]]:
    """(out, in, gain) for the transfers this manager is likely to make."""
    p = proj
    squad = [s for s in squad if s in p.index]
    moves = []
    max_moves = 0 if ft <= 0 else (1 if ft == 1 else 2)
    for k in range(max_moves):
        clubs: dict[int, int] = {}
        for s in squad:
            clubs[p.at[s, "team_id"]] = clubs.get(p.at[s, "team_id"], 0) + 1
        best = None
        for out in squad:
            o_xp, o_pos, o_team = p.at[out, "xp"], p.at[out, "position"], p.at[out, "team_id"]
            budget = bank + sell.get(out, price.get(out, 0))
            for pid, xp, team, cost in pools.get(o_pos, []):
                if xp - o_xp <= (best[2] if best else 0):
                    break  # pools are sorted, nothing better further down
                if pid in squad or cost > budget + 1e-9:
                    continue
                if clubs.get(team, 0) - (team == o_team) >= 3:
                    continue
                best = (out, pid, xp - o_xp)
                break
        threshold = ROLL_THRESHOLD if (ft == 1 and k == 0) else MULTI_THRESHOLD
        if best is None or best[2] < threshold:
            break
        out, pid, gain = best
        bank = round(bank + sell.get(out, price.get(out, 0)) - price.get(pid, 0), 1)
        squad = [pid if s == out else s for s in squad]
        moves.append(best)
    return moves


def best_xi(ids: list[int], proj: pd.DataFrame) -> list[int]:
    """Best legal XI by next-gameweek expected points."""
    rows = sorted(((pid, proj.at[pid, "position"], proj.at[pid, "xp_next"]) for pid in ids if pid in proj.index),
                  key=lambda r: -r[2])
    need = {"GKP": 1, "DEF": 3, "MID": 2, "FWD": 1}
    xi = []
    for pos, k in need.items():
        xi += [r for r in rows if r[1] == pos][:k]
    rest = [r for r in rows if r not in xi and r[1] != "GKP"]
    xi += rest[:11 - len(xi)]
    return [r[0] for r in xi]


def captain_probs(xi: list[int], proj: pd.DataFrame) -> dict[int, float]:
    xs = {pid: float(proj.at[pid, "xp_next"]) for pid in xi}
    if not xs:
        return {}
    top = max(xs.values())
    w = {pid: math.exp((x - top) / CAPTAIN_TEMPERATURE) for pid, x in xs.items()}
    total = sum(w.values())
    return {pid: v / total for pid, v in w.items()}


def simulate(sample: dict, proj: pd.DataFrame, players: pd.DataFrame, next_gw: int | None,
             sell_fn, ft_estimate) -> tuple[pd.DataFrame, list[dict], dict]:
    """Apply each manager's likely moves, then their XI and captain for next_gw.

    Returns (per-player counts, manager states, move counts {(out, in): n}).
    """
    price = players.set_index("player_id")["price_m"].to_dict()
    pools = _pool_by_position(proj, price)
    histories = sample.get("histories") or {}
    counts: dict[int, dict] = {}
    states, pairs = [], {}

    def c(pid):
        return counts.setdefault(pid, {"own": 0, "start": 0.0, "cap": 0.0, "in": 0, "out": 0})

    n = 0
    for eid, picks in sample["picks"].items():
        if not picks:
            continue
        if picks.get("active_chip") == "freehit":
            # a free hit squad reverts at the next deadline; we don't have the
            # real one, so this manager is left out of the projection
            continue
        n += 1
        st = manager_state(eid, picks, histories.get(eid), next_gw, ft_estimate)
        states.append(st)
        squad = [pk["element"] for pk in picks["picks"]]
        sell = sell_fn(picks, sample["transfers"].get(eid) or [])
        moves = likely_moves(squad, st["bank"], st["ft"], sell, proj, pools, price)
        for out, pid, _ in moves:
            c(out)["out"] += 1
            c(pid)["in"] += 1
            pairs[(out, pid)] = pairs.get((out, pid), 0) + 1
            squad = [pid if s == out else s for s in squad]
        xi = best_xi(squad, proj)
        caps = captain_probs(xi, proj)
        for pid in squad:
            c(pid)["own"] += 1
        for pid in xi:
            c(pid)["start"] += 1
            c(pid)["cap"] += caps.get(pid, 0.0)
    df = pd.DataFrame([{"player_id": pid, **v} for pid, v in counts.items()])
    df.attrs["n"] = n
    return df, states, pairs


def build_xeo(sim: pd.DataFrame, own: pd.DataFrame, proj: pd.DataFrame, players: pd.DataFrame,
              bootstrap: dict, my_squad: list[int], next_gw: int | None, rpp: float | None,
              haul_points: int) -> pd.DataFrame:
    n = sim.attrs.get("n", 0)
    if not n or sim.empty:
        return pd.DataFrame(columns=XEO_COLUMNS)
    my_xi = best_xi(my_squad, proj)
    my_cap = max(my_xi, key=lambda pid: proj.at[pid, "xp_next"]) if my_xi else None
    my_mult = {pid: (2 if pid == my_cap else 1) if pid in my_xi else 0 for pid in my_squad}
    now = own.set_index("player_id")
    fpl_net = {e["id"]: e.get("transfers_in_event", 0) - e.get("transfers_out_event", 0)
               for e in bootstrap["elements"]}
    info = players.set_index("player_id")
    ids = set(sim["player_id"]) | set(my_squad)
    s = sim.set_index("player_id")
    rows = []
    for pid in ids:
        r = s.loc[pid] if pid in s.index else {"own": 0, "start": 0, "cap": 0, "in": 0, "out": 0}
        xp = float(proj.at[pid, "xp_next"]) if pid in proj.index else 0.0
        xeo = (r["start"] + r["cap"]) / n
        mine = my_mult.get(pid, 0)
        rows.append({
            "gameweek": next_gw, "player_id": int(pid),
            "web_name": info.at[pid, "web_name"] if pid in info.index else str(pid),
            "team": info.at[pid, "team"] if pid in info.index else "",
            "position": info.at[pid, "position"] if pid in info.index else "",
            "price_m": info.at[pid, "price_m"] if pid in info.index else None,
            "xp_next": round(xp, 2),
            "own_now": float(now.at[pid, "ownership"]) if pid in now.index else 0.0,
            "eo_now": float(now.at[pid, "effective_ownership"]) if pid in now.index else 0.0,
            "predicted_in": round(r["in"] / n, 4), "predicted_out": round(r["out"] / n, 4),
            "xown": round(r["own"] / n, 4), "xstart": round(r["start"] / n, 4),
            "xcaptain": round(r["cap"] / n, 4), "xeo": round(xeo, 4),
            "fpl_net_this_week": int(fpl_net.get(pid, 0)),
            "my_multiplier": mine,
            # + = I expect to gain on the top 10k from him, - = to lose
            "exposure_pts": round((mine - xeo) * xp, 2),
            "haul_risk_ranks": (None if rpp is None else
                                int(round(haul_points * max(0.0, xeo - mine) * rpp))),
            "i_own": pid in my_squad,
        })
    df = pd.DataFrame(rows, columns=XEO_COLUMNS)
    return df.sort_values("xeo", ascending=False).reset_index(drop=True)


def _upsert(path: Path, new: pd.DataFrame, key: str, cols: list[str]) -> pd.DataFrame:
    if path.exists() and path.stat().st_size > 0 and not new.empty:
        old = pd.read_csv(path)
        old = old[~old[key].isin(new[key].unique())]
        if not old.empty:
            new = pd.concat([old, new], ignore_index=True)
    return new[cols]


# ---- orchestration ------------------------------------------------------------

def run(sample: dict, own: pd.DataFrame, proj: pd.DataFrame | None, players: pd.DataFrame,
        fixtures: pd.DataFrame, teams: pd.DataFrame, bootstrap: dict, my_picks: dict,
        next_gw: int | None, rpp: float | None, haul_points: int, powerbi_dir: Path,
        sell_fn, ft_estimate, today: str | None = None, shared: dict | None = None) -> dict:
    """Build every planner table and return the dashboard section."""
    my_squad = [pk["element"] for pk in my_picks["picks"]]
    daily = record_daily_fpl_transfers(bootstrap, next_gw, powerbi_dir / "fact_fpl_transfers_daily.csv", today)
    hist_path = powerbi_dir / "fact_top10k_ownership.csv"
    history = pd.read_csv(hist_path) if hist_path.exists() and hist_path.stat().st_size > 0 else own

    swings = fixture_swings(fixtures, teams, next_gw, own, players, my_squad)
    swings.to_csv(powerbi_dir / "fact_fixture_swing.csv", index=False, encoding="utf-8")

    xeo = pd.DataFrame(columns=XEO_COLUMNS)
    summary = pd.DataFrame(columns=SUMMARY_COLUMNS)
    pairs: dict = {}
    sim = None
    if proj is not None and not proj.empty:
        p = proj.set_index("player_id")
        sim, states, pairs = simulate(sample, p, players, next_gw, sell_fn, ft_estimate)
        xeo = build_xeo(sim, own, p, players, bootstrap, my_squad, next_gw, rpp, haul_points)
        summary = plan_summary(states)
    _upsert(powerbi_dir / "fact_top10k_xeo.csv", xeo, "gameweek", XEO_COLUMNS).to_csv(
        powerbi_dir / "fact_top10k_xeo.csv", index=False, encoding="utf-8")
    summary.to_csv(powerbi_dir / "fact_top10k_plan_summary.csv", index=False, encoding="utf-8")

    names = players.set_index("player_id")["web_name"].to_dict()
    total = max(1, sum(1 for p in sample["picks"].values() if p and p.get("active_chip") != "freehit"))
    top_pairs = sorted(pairs.items(), key=lambda kv: -kv[1])[:10]
    exposure = xeo.copy()
    expected_edge = float(exposure["exposure_pts"].sum()) if not exposure.empty else 0.0
    threats = exposure[(exposure["my_multiplier"] < exposure["xeo"]) & (exposure["xp_next"] > 0)].copy()
    threats["expected_loss"] = (threats["xeo"] - threats["my_multiplier"]) * threats["xp_next"]
    threats = threats.sort_values("expected_loss", ascending=False)
    cols = ["player_id", "web_name", "team", "position", "xp_next", "own_now", "xown", "xcaptain",
            "xeo", "eo_now", "predicted_in", "predicted_out", "my_multiplier", "exposure_pts",
            "haul_risk_ranks", "fpl_net_this_week"]
    movers = xeo.assign(net_pred=xeo["predicted_in"] - xeo["predicted_out"]) if not xeo.empty else xeo
    method = {"roll_threshold": ROLL_THRESHOLD, "multi_threshold": MULTI_THRESHOLD,
              "captain_temperature": CAPTAIN_TEMPERATURE, "swing_window": SWING_WINDOW}
    gwt, dt = gw_trend(history), daily_trend(daily, next_gw)
    pair_rows = [{"out": names.get(o, str(o)), "in": names.get(i, str(i)),
                  "share": round(k / total, 3)} for (o, i), k in top_pairs]
    if shared is not None:
        # the general part, for the friend page (friend.py): no team of mine
        from . import friend
        shared.update(friend.planner_shared(sim, summary.to_dict(orient="records"), pair_rows,
                                            gwt, dt, swings, method))
    return {
        "next_gameweek": next_gw,
        "method": {"roll_threshold": ROLL_THRESHOLD, "multi_threshold": MULTI_THRESHOLD,
                   "captain_temperature": CAPTAIN_TEMPERATURE, "swing_window": SWING_WINDOW},
        "gw_trend": gwt,
        "daily_trend": dt,
        "xeo": xeo[cols].head(25).to_dict(orient="records") if not xeo.empty else [],
        "threats": threats[cols].head(10).to_dict(orient="records") if not threats.empty else [],
        "expected_edge_pts": round(expected_edge, 2),
        "expected_edge_ranks": None if rpp is None else int(round(expected_edge * rpp)),
        "predicted_buys": (movers[movers["predicted_in"] > 0].nlargest(10, "predicted_in")[cols]
                           .to_dict(orient="records") if not movers.empty else []),
        "predicted_sells": (movers[movers["predicted_out"] > 0].nlargest(10, "predicted_out")[cols]
                            .to_dict(orient="records") if not movers.empty else []),
        "predicted_pairs": pair_rows,
        "fixture_swings": swings.to_dict(orient="records"),
        "summary": summary.to_dict(orient="records"),
    }
