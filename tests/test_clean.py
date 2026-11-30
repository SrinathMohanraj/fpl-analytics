import pandas as pd

from fpl_analytics import clean


def _history():
    return pd.DataFrame({
        "gameweek": [11, 12], "points": [31, 9], "total_points": [753, 762],
        "gw_rank": [7349299, 6318349], "overall_rank": [33619, 71212],
    })


def test_current_gw_uses_entry_overview():
    entry = {"current_event": 12, "summary_event_points": 55, "summary_event_rank": 1000,
             "summary_overall_points": 808, "summary_overall_rank": 34828}
    out = clean.apply_entry_summary(_history(), entry)
    row = out[out["gameweek"] == 12].iloc[0]
    assert (row["points"], row["total_points"], row["overall_rank"], row["gw_rank"]) == (55, 808, 34828, 1000)
    assert out[out["gameweek"] == 11].iloc[0]["total_points"] == 753


def test_missing_fields_leave_history_alone():
    out = clean.apply_entry_summary(_history(), {"current_event": 12})
    assert out.equals(_history())
    assert clean.apply_entry_summary(_history(), {}).equals(_history())
