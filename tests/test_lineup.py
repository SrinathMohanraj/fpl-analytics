"""Checks for the starting XI decider — run with: pytest"""
import pandas as pd

from fpl_analytics import lineup

# a normal 15: 2 GK, 5 DEF, 5 MID, 3 FWD
POS = ["GKP"] * 2 + ["DEF"] * 5 + ["MID"] * 5 + ["FWD"] * 3


def _squad(xp):
    return pd.DataFrame({"player_id": range(1, 16), "position": POS,
                         "web_name": [f"P{i}" for i in range(1, 16)],
                         "expected_points": xp})


def test_lineup_is_legal_and_takes_the_best_formation():
    # weak forwards, strong defenders: should go 5-4-1
    xp = [5, 1] + [6, 6, 6, 6, 6] + [5, 5, 5, 5, 1] + [4, 1, 1]
    lu = lineup.pick_lineup(_squad(xp))
    xi = lu[lu["starts"]]
    assert len(xi) == 11 and list(lu["slot"]) == list(range(1, 16))
    assert xi["position"].value_counts().to_dict() == {"DEF": 5, "MID": 4, "FWD": 1, "GKP": 1}
    assert lu.loc[lu["slot"] == 12, "position"].item() == "GKP"   # backup keeper first on bench


def test_formation_minimums_win_over_raw_points():
    # every forward is poor, but one must still start; only 2 MID allowed minimum
    xp = [5, 1] + [9, 9, 9, 9, 9] + [1, 1, 1, 1, 1] + [0.5, 0.2, 0.1]
    lu = lineup.pick_lineup(_squad(xp))
    c = lu[lu["starts"]]["position"].value_counts().to_dict()
    assert c["FWD"] == 1 and c["MID"] == 4 and c["DEF"] == 5


def test_bench_is_ordered_by_expected_points():
    xp = [5, 1] + [6, 6, 6, 2, 3] + [5, 5, 5, 5, 4] + [4, 4, 1]
    lu = lineup.pick_lineup(_squad(xp))
    bench = lu[lu["slot"] >= 13]["expected_points"].tolist()
    assert bench == sorted(bench, reverse=True)


def test_auto_subs_follow_bench_order_and_formation():
    lu = _squad([0] * 15)
    # XI: GK1, DEF 3-6 (4 DEF), MID 8-12 (5 MID), FWD 13 -> 4-5-1
    order = [1, 3, 4, 5, 6, 8, 9, 10, 11, 12, 13, 2, 7, 14, 15]
    lu["slot"] = lu["player_id"].map({pid: i + 1 for i, pid in enumerate(order)})
    minutes = {p: 90 for p in range(1, 16)}
    minutes[13] = 0      # only starting forward didn't play
    counting, subs = lineup.auto_subs(lu, minutes)
    # first bench outfielder is DEF 7, but that would leave 0 FWD -> skipped, FWD 14 comes on
    assert subs == [(13, 14)]
    assert 14 in counting and 13 not in counting and len(counting) == 11


def test_backup_keeper_only_replaces_the_keeper():
    lu = _squad([0] * 15)
    lu["slot"] = range(1, 16)       # GK1, GK2(!) in XI is not legal, so reorder
    order = [1, 3, 4, 5, 6, 8, 9, 10, 11, 13, 14, 2, 7, 12, 15]
    lu["slot"] = lu["player_id"].map({pid: i + 1 for i, pid in enumerate(order)})
    minutes = {p: 90 for p in range(1, 16)}
    minutes[3] = 0       # a defender missed out
    counting, subs = lineup.auto_subs(lu, minutes)
    assert subs == [(3, 7)]          # skips the keeper, takes DEF 7


def test_borderline_calls_get_a_reason():
    # 5th defender (3.0) only just beats the 5th midfielder (2.9)
    xp = [5, 1] + [6, 6, 6, 3.2, 3.0] + [5, 5, 5, 5, 2.9] + [4, 1, 1]
    sq = _squad(xp)
    for col, val in {"n_fixtures": 1, "availability": 1.0, "fixture_factor": 1.0,
                     "minutes_security": 1.0, "season_ppg": 4.0, "form": 4.0,
                     "threat": 1.0, "fdr": 3, "fixtures": "AAA (H) FDR 3",
                     "xg": 0.1, "xa": 0.1}.items():
        sq[col] = val
    out = lineup.explain(lineup.pick_lineup(sq))
    close = out[out["borderline"]]
    assert set(close["web_name"]) == {"P6", "P7", "P12"}   # both weaker defenders are close to P12
    assert close["reason"].str.startswith("Close call").all()
