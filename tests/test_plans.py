"""Checks for the top-10k planner (trends, xEO, inferred plans) — run with: pytest"""
import pandas as pd

from fpl_analytics import plans, transfers


def _proj(rows):
    """rows: (player_id, position, team_id, xp over horizon, xp next GW, availability)"""
    return pd.DataFrame(rows, columns=["player_id", "position", "team_id", "xp", "xp_next",
                                       "availability"]).set_index("player_id")


def test_one_free_transfer_rolls_unless_the_gain_is_big():
    proj = _proj([(1, "MID", 1, 10.0, 3.0, 1.0), (2, "MID", 2, 11.0, 3.5, 1.0),
                  (3, "MID", 3, 15.0, 5.0, 1.0)])
    price = {1: 5.0, 2: 5.0, 3: 6.0}
    pools = plans._pool_by_position(proj, price)
    # 1 FT, best affordable swap gains only 1 pt (player 3 too dear): roll
    assert plans.likely_moves([1], 0.0, 1, {1: 5.0}, proj, pools, price) == []
    # with £1m in the bank, 1 -> 3 gains 5: move
    assert plans.likely_moves([1], 1.0, 1, {1: 5.0}, proj, pools, price) == [(1, 3, 5.0)]
    # no free transfers: no moves (hits aren't modelled)
    assert plans.likely_moves([1], 1.0, 0, {1: 5.0}, proj, pools, price) == []


def test_injured_starter_is_sold_and_club_limit_holds():
    proj = _proj([(1, "FWD", 1, 0.0, 0.0, 0.0),     # injured
                  (2, "FWD", 2, 9.0, 3.0, 1.0),     # club 2 already has 3 of mine
                  (3, "FWD", 3, 8.0, 2.5, 1.0),
                  (10, "DEF", 2, 5.0, 2.0, 1.0), (11, "DEF", 2, 5.0, 2.0, 1.0),
                  (12, "DEF", 2, 5.0, 2.0, 1.0)])
    price = {pid: 5.0 for pid in proj.index}
    pools = plans._pool_by_position(proj, price)
    moves = plans.likely_moves([1, 10, 11, 12], 0.0, 1, {}, proj, pools, price)
    assert moves == [(1, 3, 8.0)]


def test_best_xi_and_captain_odds():
    rows = [(1, "GKP", 1, 0, 4.0, 1), (2, "GKP", 1, 0, 3.0, 1)]
    rows += [(10 + i, "DEF", 1, 0, 2.0 + i, 1) for i in range(5)]
    rows += [(20 + i, "MID", 1, 0, 3.0 + i, 1) for i in range(5)]
    rows += [(30 + i, "FWD", 1, 0, 1.0 + i, 1) for i in range(3)]
    proj = _proj(rows)
    xi = plans.best_xi(list(proj.index), proj)
    assert len(xi) == 11 and 1 in xi and 2 not in xi
    assert sum(proj.loc[xi, "position"] == "DEF") >= 3
    caps = plans.captain_probs(xi, proj)
    assert abs(sum(caps.values()) - 1) < 1e-9
    assert max(caps, key=caps.get) == 24          # the 7-point midfielder


def test_fixture_swings_flag_sell_and_buy_windows():
    teams = pd.DataFrame({"team_id": [1, 2], "short_name": ["EAS", "HAR"]})
    fx = pd.DataFrame([{"gameweek": g, "team_id": 1, "difficulty": 2 if g < 7 else 5} for g in range(4, 10)] +
                      [{"gameweek": g, "team_id": 2, "difficulty": 5 if g < 7 else 2} for g in range(4, 10)])
    own = pd.DataFrame({"player_id": [1], "owners": [4], "sample_size": [4]})
    players = pd.DataFrame({"player_id": [1], "team_id": [1]})
    sw = plans.fixture_swings(fx, teams, 4, own, players, [1]).set_index("team")
    assert sw.loc["EAS", "outlook"].startswith("Turning hard")
    assert sw.loc["HAR", "outlook"].startswith("Turning easy")
    assert sw.loc["EAS", "top10k_assets_per_manager"] == 1.0 and sw.loc["EAS", "i_own"]


def test_chips_left_count_only_this_half():
    hist = {"current": [{"event": g, "event_transfers": 0} for g in range(1, 21)],
            "chips": [{"event": 3, "name": "wildcard"}, {"event": 20, "name": "bboost"}]}
    st = plans.manager_state(1, {"entry_history": {"bank": 12}}, hist, 21,
                             transfers.free_transfers_estimate)
    assert st["bank"] == 1.2
    assert "wildcard" in st["chips_left"] and "bboost" not in st["chips_left"]
    summary = plans.plan_summary([st]).set_index("metric")["value"]
    assert summary["wildcard_left_share"] == 1.0 and summary["bboost_left_share"] == 0.0


def test_daily_snapshot_replaces_same_day_and_keeps_others(tmp_path):
    boot = {"teams": [{"id": 1, "short_name": "AAA"}],
            "elements": [{"id": 7, "web_name": "Busy", "team": 1, "element_type": 3,
                          "transfers_in_event": 9000, "transfers_out_event": 1000,
                          "selected_by_percent": "0.5"},
                         {"id": 8, "web_name": "Quiet", "team": 1, "element_type": 3,
                          "transfers_in_event": 10, "transfers_out_event": 10,
                          "selected_by_percent": "0.2"}]}
    path = tmp_path / "daily.csv"
    plans.record_daily_fpl_transfers(boot, 12, path, "2026-11-28")
    plans.record_daily_fpl_transfers(boot, 12, path, "2026-11-29")
    df = plans.record_daily_fpl_transfers(boot, 12, path, "2026-11-29")
    assert sorted(df["snapshot_date"]) == ["2026-11-28", "2026-11-29"]   # quiet player dropped
    trend = plans.daily_trend(df, 12)
    assert trend["risers"][0]["by_day"] == [8000, 8000]


def test_gw_trend_compares_last_two_gameweeks():
    hist = pd.DataFrame([
        {"gameweek": 10, "player_id": 1, "web_name": "A", "team": "X", "position": "MID", "ownership": 0.2, "i_own": False},
        {"gameweek": 11, "player_id": 1, "web_name": "A", "team": "X", "position": "MID", "ownership": 0.5, "i_own": False},
        {"gameweek": 11, "player_id": 2, "web_name": "B", "team": "X", "position": "MID", "ownership": 0.1, "i_own": True},
    ])
    t = plans.gw_trend(hist)
    assert (t["from_gw"], t["to_gw"]) == (10, 11)
    assert t["risers"][0]["web_name"] == "A" and abs(t["risers"][0]["change"] - 0.3) < 1e-9
