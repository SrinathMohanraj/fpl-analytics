"""Checks for the friend page projections — run with: pytest"""
import json

from fpl_analytics import friend
from test_transfers import BOOTSTRAP, EVENT_LIVE, FIXTURES


def test_projections_cover_every_player(tmp_path):
    raw = {"bootstrap": BOOTSTRAP, "fixtures": FIXTURES, "event_live": EVENT_LIVE}
    out = friend.pipeline_step(raw, tmp_path)
    saved = json.loads((tmp_path / friend.OUT_NAME).read_text())
    assert saved["next_gameweek"] == 4
    assert saved["horizon"] == [4, 5, 6]
    assert len(saved["players"]) == 36
    p = {r["id"]: r for r in out["players"]}
    assert len(p[36]["xp"]) == 3
    assert p[36]["xp"][0] > p[1]["xp"][0]   # higher ids scored more
    assert p[36]["cost_change_start"] == 2 and p[36]["price"] == 8.6
    # nothing about any manager's team goes in the file
    assert not {"entry", "picks", "entry_id"} & set(saved)


def test_no_event_live_writes_nothing(tmp_path):
    assert friend.pipeline_step({"bootstrap": BOOTSTRAP}, tmp_path) == {}
    assert not (tmp_path / friend.OUT_NAME).exists()
