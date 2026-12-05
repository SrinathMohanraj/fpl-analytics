import json

from fpl_analytics import planned


def _bootstrap():
    teams = [{"id": i, "name": f"Team {i}", "short_name": f"T{i}"} for i in range(1, 6)]
    els = []
    pid = 1
    for team in range(1, 6):
        for etype in (1, 2, 3, 4):
            els.append({"id": pid, "web_name": f"P{pid}", "first_name": "First", "second_name": f"P{pid}",
                        "team": team, "element_type": etype, "now_cost": 50 + pid,
                        "cost_change_start": 0, "selected_by_percent": "1.0"})
            pid += 1
    els.append({"id": 99, "web_name": "Barnes", "first_name": "Harvey", "second_name": "Barnes",
                "team": 5, "element_type": 3, "now_cost": 63, "cost_change_start": 0,
                "selected_by_percent": "20.0"})
    return {"elements": els, "teams": teams}


def _picks(ids):
    return {"picks": [{"element": e, "position": i + 1, "multiplier": 1 if i < 11 else 0,
                       "is_captain": i == 0, "is_vice_captain": i == 1}
                      for i, e in enumerate(ids)],
            "entry_history": {"bank": 10}}


SQUAD = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15]


def test_resolve_by_id_name_and_team():
    b = _bootstrap()
    assert planned.resolve(7, b) == 7
    assert planned.resolve("7", b) == 7
    assert planned.resolve("barnes", b) == 99
    assert planned.resolve("Barnes (T5)", b) == 99
    assert planned.resolve("Harvey Barnes", b) == 99
    assert planned.resolve("Nobody", b) is None


def test_transfer_takes_the_slot_and_moves_the_bank():
    b = _bootstrap()
    # player 3 is a MID (element_type 3) costing 5.3, Barnes costs 6.3
    new, applied, notes = planned.apply_transfers(_picks(SQUAD), [(3, 99, "saved")], b)
    slot = {pk["element"]: pk["position"] for pk in new["picks"]}
    assert 3 not in slot and slot[99] == 3
    assert new["entry_history"]["bank"] == 10 + 53 - 63
    assert applied[0]["in_name"] == "Barnes (T5)" and not notes


def test_bad_transfers_are_skipped_with_a_note():
    b = _bootstrap()
    moves = [(4, 99, "saved"),    # FWD -> MID
             (50, 99, "saved"),   # not in my squad
             (3, 1, "saved")]     # already own player 1
    new, applied, notes = planned.apply_transfers(_picks(SQUAD), moves, b)
    assert not applied and len(notes) == 3
    assert [pk["element"] for pk in new["picks"]] == SQUAD


def test_three_per_club_rule():
    b = _bootstrap()
    squad = [1, 2, 3, 4, 17, 18, 19, 6, 7, 8, 9, 10, 11, 12, 13]  # three from team 5 (17-19)
    _, applied, notes = planned.apply_transfers(_picks(squad), [(3, 99, "saved")], b)
    assert not applied and "3 from that club" in notes[0]


def test_next_squad_uses_newest_file_for_the_next_gameweek_only(tmp_path):
    b = _bootstrap()
    raw = {"bootstrap": b, "entry_picks": _picks(SQUAD), "current_event": 14,
           "entry_transfers": []}
    (tmp_path / "a.json").write_text(json.dumps(
        {"gameweek": 15, "saved_at": "2026-12-05T10:00:00Z", "transfers": [{"out": "P7", "in": 99}]}))
    (tmp_path / "b.json").write_text(json.dumps(
        {"gameweek": 15, "saved_at": "2026-12-06T10:00:00Z", "transfers": [{"out": "P3", "in": "Barnes"}]}))
    nxt = planned.next_squad(raw, 15, tmp_path)
    assert nxt["plan_file"] == "b.json"
    assert [a["out_id"] for a in nxt["applied"]] == [3]

    stale = planned.next_squad(raw, 16, tmp_path)   # deadline passed: FPL has it now
    assert stale["applied"] == [] and stale["picks"] == raw["entry_picks"]


def test_transfers_fpl_already_shows_are_applied_once(tmp_path):
    b = _bootstrap()
    raw = {"bootstrap": b, "entry_picks": _picks(SQUAD), "current_event": 14,
           "entry_transfers": [{"element_out": 3, "element_in": 99, "event": 15, "time": "t"},
                               {"element_out": 7, "element_in": 6, "event": 14, "time": "s"}]}
    (tmp_path / "a.json").write_text(json.dumps(
        {"gameweek": 15, "transfers": [{"out": 3, "in": 99}]}))
    nxt = planned.next_squad(raw, 15, tmp_path)
    assert [(a["out_id"], a["source"]) for a in nxt["applied"]] == [(3, "FPL")]
    assert not nxt["notes"]
