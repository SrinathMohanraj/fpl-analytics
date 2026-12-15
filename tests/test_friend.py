"""Checks for the friend page's shared data — run with: pytest"""
import json

from fpl_analytics import friend
from test_transfers import BOOTSTRAP, EVENT_LIVE, FIXTURES


def _raw():
    return {"bootstrap": BOOTSTRAP, "fixtures": FIXTURES, "event_live": EVENT_LIVE,
            "current_event": 3,
            "_friend_common": {"value_picks_overall": [], "value_picks_by_position": {},
                               "differentials": [], "injury_watch": []}}


def test_shared_file_has_every_player_and_no_team(tmp_path):
    out = friend.pipeline_step(_raw(), tmp_path)
    text = (tmp_path / friend.OUT_NAME).read_text()
    saved = json.loads(text)
    assert "NaN" not in text
    assert saved["next_gameweek"] == 4 and saved["horizon"] == [4, 5, 6]
    assert len(saved["players"]["id"]) == 36
    # backtest gameweeks (3 is the first) and the next three
    assert list(saved["past"]) == ["3"]
    assert list(saved["ahead"]) == ["4", "5", "6"]
    nxt = saved["ahead"]["4"]
    assert len(nxt["expected_points"]) == 36 and "reason" not in nxt
    ix = saved["players"]["id"].index(36)
    assert nxt["expected_points"][ix] > nxt["expected_points"][0]
    assert saved["live"]["3"]["pts"][ix] == 12
    # nothing about any manager's own team
    assert not {"entry", "picks", "entry_id", "summary"} & set(saved)
    assert out["common"]["differentials"] == []


def test_strip_removes_my_fields():
    rows = [{"player_id": 1, "i_own": True, "my_multiplier": 2, "exposure": 0.5, "xeo": 0.3}]
    assert friend._strip(rows) == [{"player_id": 1, "xeo": 0.3}]


def test_no_event_live_writes_nothing(tmp_path):
    assert friend.pipeline_step({"bootstrap": BOOTSTRAP}, tmp_path) == {}
    assert not (tmp_path / friend.OUT_NAME).exists()


def test_transfers_run_leaves_general_top10k_data_for_the_friend_page(tmp_path):
    from fpl_analytics import transfers
    from test_transfers import ME, RAW, SAMPLE
    raw = dict(RAW)
    transfers.run(raw, ME, tmp_path, [], fetcher=lambda gw, rank: SAMPLE)
    t = raw["_friend_top10k"]
    assert t["sample_size"] > 0 and t["ownership"]
    assert all("i_own" not in r and "my_multiplier" not in r for r in t["ownership"])
    assert all(r["owners"] > 0 for r in t["ownership"])
    p = t["planner"]
    assert p["n"] > 0 and p["sim"] and "fixture_swings" in p
    assert all("i_own" not in r for r in p["fixture_swings"])
    json.dumps(t, allow_nan=False)
