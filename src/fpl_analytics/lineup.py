"""Starting XI decider: pick my best legal XI and bench order, and backtest it.

For the next gameweek, every player in my 15 gets the captain picker's
expected points (captain.score_players: season points per game, xG/xA, recent
form, minutes, fixture and injury flags). The decider then tries every legal
formation (1 GK, 3-5 DEF, 2-5 MID, 1-3 FWD) and keeps the XI with the most
expected points. The bench is the backup keeper plus the other three in order
of expected points, so the most useful player is first in line for an
automatic substitution.

Borderline calls: a starter and a benched player who could swap places (same
formation rules) and are within BORDERLINE expected points of each other. Each
one gets a short reason saying what tipped it (fixture, minutes, form...).

Backtest: for each finished gameweek, the decider picks an XI from the 15 I
actually had, using only data from before that deadline. Then both line-ups
(mine and the decider's) go through FPL's automatic substitution rules with the
real minutes, and the bench points left over are compared. The squad's total
points are fixed, so every bench point saved is a point gained. The armband is
left out (the captain is the same choice either way), and Bench Boost weeks are
skipped (nothing is left on the bench).
"""
from __future__ import annotations

from itertools import product
from pathlib import Path

import pandas as pd

from . import captain, powerbi

FORMATION = {"GKP": (1, 1), "DEF": (3, 5), "MID": (2, 5), "FWD": (1, 3)}
OUTFIELD = ("DEF", "MID", "FWD")
BORDERLINE = 1.0   # expected-points gap that counts as a close call


# ---- choosing the XI ---------------------------------------------------------

def _formations(counts: dict) -> list[tuple[int, int, int]]:
    """Every (DEF, MID, FWD) split of 10 outfielders the squad can field."""
    out = []
    for d, m, f in product(range(3, 6), range(2, 6), range(1, 4)):
        if d + m + f == 10 and d <= counts.get("DEF", 0) and m <= counts.get("MID", 0) \
                and f <= counts.get("FWD", 0):
            out.append((d, m, f))
    return out


def _order(df: pd.DataFrame, value: str) -> pd.DataFrame:
    # ties: the better season record first, then the lower id (stable output)
    keys = [value] + [c for c in ("season_ppg",) if c in df.columns and c != value] + ["player_id"]
    asc = [False] * (len(keys) - 1) + [True]
    return df.sort_values(keys, ascending=asc)


def pick_lineup(df: pd.DataFrame, value: str = "expected_points") -> pd.DataFrame:
    """Best legal XI + bench order from a squad, by the `value` column.

    Returns the squad with `slot` (1-11 starters in GK, DEF, MID, FWD order;
    12 = backup keeper; 13-15 = outfield bench in order) and `starts`.
    """
    df = df.copy()
    counts = df["position"].value_counts().to_dict()
    by_pos = {pos: _order(df[df["position"] == pos], value) for pos in FORMATION}
    best, best_total = None, None
    for d, m, f in _formations(counts):
        n = {"GKP": 1, "DEF": d, "MID": m, "FWD": f}
        total = sum(by_pos[p][value].head(n[p]).sum() for p in FORMATION)
        if best_total is None or total > best_total + 1e-9:
            best, best_total = n, total
    if best is None:
        raise ValueError("squad can't field a legal XI")

    starters = pd.concat([by_pos[p].head(best[p]) for p in FORMATION])
    rest = df[~df["player_id"].isin(starters["player_id"])]
    bench_gk = _order(rest[rest["position"] == "GKP"], value)
    bench_out = _order(rest[rest["position"] != "GKP"], value)
    ordered = pd.concat([starters, bench_gk, bench_out])
    ordered["slot"] = range(1, len(ordered) + 1)
    ordered["starts"] = ordered["slot"] <= 11
    return ordered.reset_index(drop=True)


def _counts(df: pd.DataFrame) -> dict:
    return df["position"].value_counts().to_dict()


def _legal(counts: dict) -> bool:
    return all(lo <= counts.get(p, 0) <= hi for p, (lo, hi) in FORMATION.items())


def _can_swap(xi: pd.DataFrame, out_pos: str, in_pos: str) -> bool:
    c = _counts(xi)
    c[out_pos] = c.get(out_pos, 0) - 1
    c[in_pos] = c.get(in_pos, 0) + 1
    return _legal(c)


# ---- reasons -----------------------------------------------------------------

def _edge(a, b) -> str:
    """What gives player a the edge over player b, in a few words."""
    if b["n_fixtures"] == 0 and a["n_fixtures"] > 0:
        return f"{b['web_name']} has no fixture"
    if b["availability"] < a["availability"]:
        return f"{b['web_name']} is an injury doubt"
    if a["n_fixtures"] > b["n_fixtures"]:
        return "double gameweek"
    diffs = []
    if abs(a["fixture_factor"] - b["fixture_factor"]) >= 0.1:
        good = a if a["fixture_factor"] > b["fixture_factor"] else b
        diffs.append((abs(a["fixture_factor"] - b["fixture_factor"]) * 4, good is a,
                      f"easier fixture ({good['fixtures']})"))
    if abs(a["minutes_security"] - b["minutes_security"]) >= 0.15:
        good = a if a["minutes_security"] > b["minutes_security"] else b
        diffs.append((abs(a["minutes_security"] - b["minutes_security"]) * 4, good is a,
                      f"surer of minutes ({good['minutes_security'] * 90:.0f} min avg)"))
    if abs(a["season_ppg"] - b["season_ppg"]) >= 0.5:
        good = a if a["season_ppg"] > b["season_ppg"] else b
        diffs.append((abs(a["season_ppg"] - b["season_ppg"]), good is a,
                      f"better season ({good['season_ppg']:.1f} pts/game)"))
    if abs(a["form"] - b["form"]) >= 1.0:
        good = a if a["form"] > b["form"] else b
        diffs.append((abs(a["form"] - b["form"]) * 0.5, good is a,
                      f"better form ({good['form']:.1f} pts in last {captain.FORM_WINDOW})"))
    if abs(a["threat"] - b["threat"]) >= 0.5:
        good = a if a["threat"] > b["threat"] else b
        diffs.append((abs(a["threat"] - b["threat"]), good is a, "more xG/xA"))
    mine = [d for d in sorted(diffs, key=lambda x: -x[0]) if d[1]]
    theirs = [d for d in sorted(diffs, key=lambda x: -x[0]) if not d[1]]
    text = ", ".join(d[2] for d in mine[:2]) or "slightly higher expected points"
    if theirs:
        text += f"; {b['web_name']} has {theirs[0][2]}"
    return text


def _cap(text: str) -> str:
    return text[:1].upper() + text[1:]


def explain(lineup: pd.DataFrame, borderline: float = BORDERLINE) -> pd.DataFrame:
    """Add `rival` (the closest player on the other side of the line),
    `margin` (expected-points gap to them), `borderline` and `reason`."""
    df = lineup.copy()
    xi = df[df["starts"]]
    bench = df[~df["starts"]]
    rows = {r["player_id"]: r for _, r in df.iterrows()}
    rival, margin = {}, {}
    for _, s in xi.iterrows():
        opts = [b for _, b in bench.iterrows()
                if (b["position"] == "GKP") == (s["position"] == "GKP")
                and _can_swap(xi, s["position"], b["position"])]
        if opts:
            b = max(opts, key=lambda r: r["expected_points"])
            rival[s["player_id"]] = b["player_id"]
            margin[s["player_id"]] = s["expected_points"] - b["expected_points"]
    for _, b in bench.iterrows():
        opts = [s for _, s in xi.iterrows()
                if (b["position"] == "GKP") == (s["position"] == "GKP")
                and _can_swap(xi, s["position"], b["position"])]
        if opts:
            s = min(opts, key=lambda r: r["expected_points"])
            rival[b["player_id"]] = s["player_id"]
            margin[b["player_id"]] = s["expected_points"] - b["expected_points"]

    names = df.set_index("player_id")["web_name"]
    df["rival"] = df["player_id"].map(rival).map(names)
    df["margin"] = df["player_id"].map(margin).round(2)
    df["borderline"] = df["margin"].notna() & (df["margin"] < borderline) \
        & (df["position"] != "GKP")
    reasons = []
    for _, r in df.iterrows():
        other = rows.get(rival.get(r["player_id"]))
        if r["borderline"] and other is not None:
            if r["starts"]:
                reasons.append(f"Close call: starts over {other['web_name']} by "
                               f"{r['margin']:.1f} xP. {_cap(_edge(r, other))}.")
            else:
                reasons.append(f"Close call: {r['margin']:.1f} xP behind {other['web_name']}. "
                               f"{_cap(_edge(other, r))}.")
        elif r["position"] == "GKP" and not r["starts"]:
            reasons.append("Backup keeper (only comes on if the starter doesn't play)")
        else:
            reasons.append(captain._reason(r))
    df["reason"] = reasons
    return df


# ---- automatic substitutions -------------------------------------------------

def auto_subs(lineup: pd.DataFrame, minutes: dict) -> tuple[set, list]:
    """Apply FPL's automatic substitution rules.

    `lineup` has player_id, position, slot (1-15). A starter with 0 minutes is
    replaced by the first bench player (in order) who played, keeping a legal
    formation; the backup keeper can only replace the keeper.
    Returns (ids of the 11 who count, [(out_id, in_id), ...]).
    """
    lu = lineup.sort_values("slot")
    xi = lu[lu["slot"] <= 11]
    bench = list(lu[lu["slot"] > 11].itertuples())
    counting = {r.player_id: r.position for r in xi.itertuples()}
    used, subs = set(), []
    for s in xi.itertuples():
        if minutes.get(s.player_id, 0) > 0:
            continue
        for b in bench:
            if b.player_id in used or minutes.get(b.player_id, 0) <= 0:
                continue
            if (b.position == "GKP") != (s.position == "GKP"):
                continue
            trial = dict(counting)
            del trial[s.player_id]
            trial[b.player_id] = b.position
            c = pd.Series(list(trial.values())).value_counts().to_dict()
            # FPL keeps the formation legal (min 3 DEF, 2 MID, 1 FWD)
            if all(c.get(p, 0) >= FORMATION[p][0] for p in OUTFIELD):
                counting = trial
                used.add(b.player_id)
                subs.append((s.player_id, b.player_id))
                break
    return set(counting), subs


# ---- next gameweek -----------------------------------------------------------

def decide(tables: dict, squad_ids, gameweek: int, availability: dict | None = None,
           current_xi=None) -> pd.DataFrame:
    """The recommended XI and bench order for `gameweek`, with reasons.

    `current_xi` (my starters right now) adds a `change` column: what to move.
    """
    scored = captain.score_players(tables["fact_player_gw"], tables["fact_team_fixture"],
                                   tables["dim_player"], tables["dim_team"], gameweek,
                                   player_ids=list(squad_ids), availability=availability)
    df = explain(pick_lineup(scored))
    xp_rank = df["expected_points"].rank(method="first", ascending=False)
    df["is_captain"] = xp_rank == 1
    df["is_vice_captain"] = xp_rank == 2
    df["role"] = ["Start" if s <= 11 else ("Bench GK" if p == "GKP" else f"Bench {s - 12}")
                  for s, p in zip(df["slot"], df["position"])]
    if current_xi is not None:
        cur = set(current_xi)
        df["currently_starting"] = df["player_id"].isin(cur)
        df["change"] = ["Start him" if (s and not c) else ("Bench him" if (c and not s) else "")
                        for s, c in zip(df["starts"], df["currently_starting"])]
    else:
        df["currently_starting"] = pd.NA
        df["change"] = ""
    df["gameweek"] = gameweek
    cols = ["gameweek", "slot", "role", "player_id", "web_name", "position", "fixtures",
            "expected_points", "starts", "is_captain", "is_vice_captain", "currently_starting",
            "change", "borderline", "rival", "margin", "minutes_security", "availability",
            "reason"]
    return df[cols].round({"minutes_security": 2})


# ---- backtest ----------------------------------------------------------------

def _hindsight_best(squad: pd.DataFrame, pts: dict) -> float:
    """The most points any legal XI from this 15 could have scored."""
    df = squad[["player_id", "position"]].copy()
    df["actual"] = df["player_id"].map(pts).fillna(0.0)
    best = pick_lineup(df, value="actual")
    return float(best.loc[best["starts"], "actual"].sum())


def backtest(tables: dict, first_gw: int = 3, finished_only: bool = True) -> pd.DataFrame:
    """For each gameweek: bench points I left vs what the decider would have left.

    Uses the 15 I actually owned that week and only data from before the
    deadline. Both line-ups go through the automatic substitution rules with
    the real minutes. Points are without the armband.
    """
    squad = tables["fact_my_squad"]
    pgw = tables["fact_player_gw"]
    pos = tables["dim_player"].set_index("player_id")["position"]
    names = tables["dim_player"].set_index("player_id")["web_name"]
    finished = None
    if finished_only and "dim_gameweek" in tables:
        g = tables["dim_gameweek"]
        finished = set(g.loc[g["finished"].astype(str).str.lower() == "true", "gameweek"])
    official = {}
    if "fact_my_gw" in tables:
        official = tables["fact_my_gw"].set_index("gameweek")["bench_points"].to_dict()

    rows = []
    for gw in sorted(squad["gameweek"].unique()):
        if gw < first_gw or (finished is not None and gw not in finished):
            continue
        sq = squad[squad["gameweek"] == gw].copy()
        sq["position"] = sq["player_id"].map(pos)
        # Bench Boost: every player counts, so there is no bench to optimise
        if ((sq["squad_slot"] > 11) & (sq["multiplier"] > 0)).any():
            continue
        week = pgw[pgw["gameweek"] == gw]
        pts = week.groupby("player_id")["total_points"].sum().to_dict()
        mins = week.groupby("player_id")["minutes"].sum().to_dict()
        total = float(sum(pts.get(p, 0.0) for p in sq["player_id"]))

        mine = sq.rename(columns={"squad_slot": "slot"})[["player_id", "position", "slot"]]
        my_count, _ = auto_subs(mine, mins)
        my_xi_pts = float(sum(pts.get(p, 0.0) for p in my_count))

        scored = captain.score_players(pgw, tables["fact_team_fixture"], tables["dim_player"],
                                       tables["dim_team"], int(gw),
                                       player_ids=list(sq["player_id"]))
        pick = pick_lineup(scored)
        pk_count, pk_subs = auto_subs(pick, mins)
        pk_xi_pts = float(sum(pts.get(p, 0.0) for p in pk_count))

        my_xi = set(mine.loc[mine["slot"] <= 11, "player_id"])
        pk_xi = set(pick.loc[pick["starts"], "player_id"])
        swapped_in = sorted(pk_xi - my_xi, key=lambda p: -pts.get(p, 0))
        swapped_out = sorted(my_xi - pk_xi, key=lambda p: -pts.get(p, 0))
        fmt = lambda ids: ", ".join(f"{names.get(p, p)} ({pts.get(p, 0):.0f})" for p in ids)
        best = _hindsight_best(sq, pts)
        rows.append({
            "gameweek": int(gw),
            "squad_points": total,
            "my_xi_points": my_xi_pts,
            "my_bench_points": total - my_xi_pts,
            "official_bench_points": official.get(gw),
            "decider_xi_points": pk_xi_pts,
            "decider_bench_points": total - pk_xi_pts,
            "best_xi_points": best,
            "best_bench_points": total - best,
            "decider_vs_me": pk_xi_pts - my_xi_pts,
            "decider_started": fmt(swapped_in),
            "decider_benched": fmt(swapped_out),
            "decider_auto_subs": len(pk_subs),
        })
    return pd.DataFrame(rows)


def backtest_summary(bt: pd.DataFrame) -> dict:
    if bt.empty:
        return {}
    return {
        "gameweeks": int(len(bt)),
        "from_gw": int(bt["gameweek"].min()),
        "to_gw": int(bt["gameweek"].max()),
        "my_bench_points": float(bt["my_bench_points"].sum()),
        "decider_bench_points": float(bt["decider_bench_points"].sum()),
        "best_bench_points": float(bt["best_bench_points"].sum()),
        "points_saved": float(bt["decider_vs_me"].sum()),
        "max_saveable": float((bt["my_bench_points"] - bt["best_bench_points"]).sum()),
        "decider_better_weeks": int((bt["decider_vs_me"] > 0).sum()),
        "decider_worse_weeks": int((bt["decider_vs_me"] < 0).sum()),
        "same_weeks": int((bt["decider_vs_me"] == 0).sum()),
    }


def build(tables: dict, next_gw: int | None, squad_ids, availability: dict | None = None,
          current_xi=None) -> dict:
    bt = backtest(tables)
    pick = (decide(tables, squad_ids, next_gw, availability, current_xi)
            if next_gw is not None else pd.DataFrame())
    summary = backtest_summary(bt)
    if not pick.empty and current_xi is not None:
        cur = pick[pick["currently_starting"].astype(bool)]
        summary["next_gw_xp_decider"] = round(float(pick.loc[pick["starts"], "expected_points"].sum()), 2)
        summary["next_gw_xp_current"] = round(float(cur["expected_points"].sum()), 2)
        summary["next_gw_changes"] = int((pick["change"] == "Start him").sum())
    return {"next_gameweek": next_gw, "lineup": pick, "backtest": bt, "summary": summary}


def _write(result: dict, out_dir: Path) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    result["lineup"].to_csv(out_dir / "fact_lineup_pick.csv", index=False, encoding="utf-8")
    result["backtest"].to_csv(out_dir / "fact_lineup_backtest.csv", index=False, encoding="utf-8")
    return {
        "next_gameweek": result["next_gameweek"],
        "lineup": result["lineup"].astype(object).where(result["lineup"].notna(), None)
                  .to_dict(orient="records"),
        "backtest": result["backtest"].astype(object)
                    .where(result["backtest"].notna(), None).to_dict(orient="records"),
        "summary": result["summary"],
    }


def pipeline_step(raw: dict, players: pd.DataFrame, out_dir: Path) -> dict:
    """Run inside pipeline.py: write 2 Power BI CSVs, return the dashboard section."""
    if "event_live" not in raw or "picks_by_gw" not in raw:
        return {}
    fact_player_gw = powerbi.build_fact_player_gw(raw["event_live"])
    tables = {
        "fact_player_gw": fact_player_gw,
        "fact_team_fixture": powerbi.build_fact_team_fixture(raw["fixtures"]),
        "dim_player": powerbi.build_dim_player(raw["bootstrap"]),
        "dim_team": powerbi.build_dim_team(raw["bootstrap"]),
        "dim_gameweek": powerbi.build_dim_gameweek(raw["bootstrap"]),
        "fact_my_squad": powerbi.build_fact_my_squad(raw["picks_by_gw"], fact_player_gw),
    }
    hist = raw.get("entry_history", {}).get("current", [])
    if hist:
        tables["fact_my_gw"] = pd.DataFrame(
            [{"gameweek": h["event"], "bench_points": h.get("points_on_bench")} for h in hist])
    picks = (raw.get("next_picks") or raw["entry_picks"])["picks"]  # incl. planned transfers
    result = build(tables, captain.next_gameweek(raw["bootstrap"]),
                   [p["element"] for p in picks], captain.availability_from_players(players),
                   current_xi=[p["element"] for p in picks if p["position"] <= 11])
    return _write(result, out_dir)


def run_offline(powerbi_dir: Path, dashboard_json: list[Path] | None = None) -> dict:
    """Run from the saved data/powerbi CSVs (no internet). Rewrites the two
    line-up CSVs and, if given, the `lineup_decider` section of dashboard.json."""
    import json

    names = ["fact_player_gw", "fact_team_fixture", "dim_player", "dim_team",
             "fact_my_squad", "dim_gameweek", "fact_my_gw"]
    tables = {n: pd.read_csv(powerbi_dir / f"{n}.csv") for n in names}
    squad = tables["fact_my_squad"]
    latest = squad[squad["gameweek"] == squad["gameweek"].max()]
    gws = tables["dim_gameweek"]
    unfinished = gws[gws["finished"].astype(str).str.lower() != "true"]["gameweek"]
    # the next deadline is the first gameweek that hasn't started
    current = gws.loc[gws["is_current"].astype(str).str.lower() == "true", "gameweek"]
    later = unfinished[unfinished > (int(current.iloc[0]) if len(current) else 0)]
    next_gw = int(later.min()) if len(later) else None
    players = tables["dim_player"]
    availability = dict(zip(players["player_id"],
                            players["status"].map(captain.STATUS_AVAILABILITY).fillna(1.0)))
    result = build(tables, next_gw, latest["player_id"], availability,
                   current_xi=latest.loc[latest["squad_slot"] <= 11, "player_id"])
    section = _write(result, powerbi_dir)
    for path in dashboard_json or []:
        payload = json.loads(path.read_text())
        payload["lineup_decider"] = section
        path.write_text(json.dumps(payload, indent=2, default=str))
    return section


if __name__ == "__main__":
    # python -m fpl_analytics.lineup   (refresh the decider from saved CSVs)
    root = Path(__file__).resolve().parents[2]
    out = run_offline(root / "data" / "powerbi",
                      [root / "data" / "processed" / "dashboard.json",
                       root / "dashboard" / "data" / "dashboard.json"])
    print(f"GW{out['next_gameweek']} XI:",
          ", ".join(r["web_name"] for r in out["lineup"] if r["starts"]))
    print("Bench:", ", ".join(r["web_name"] for r in out["lineup"] if not r["starts"]))
    print("Backtest:", out["summary"])
