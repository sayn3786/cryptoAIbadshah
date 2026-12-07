import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import hl_universe_check as u                                         # noqa: E402


def test_compare_and_render():
    top = [{"symbol": "BTC", "name": "Bitcoin", "rank": 1, "mcap": 2e12},
           {"symbol": "DOGE", "name": "Dogecoin", "rank": 8, "mcap": 3e10},
           {"symbol": "CRO", "name": "Cronos", "rank": 30, "mcap": 5e9}]
    hl = {"BTC": {"hl": "BTC", "vol_usd": 1e9, "oi_usd": 2e9, "max_lev": 40},
          "DOGE": {"hl": "DOGE", "vol_usd": 1e8, "oi_usd": 2e8, "max_lev": 10}}
    res = u.compare(top, hl, ["BTC", "QNT"])
    assert [c["symbol"] for c in res["missing"]] == ["DOGE"]
    assert [c["symbol"] for c in res["top_not_on_hl"]] == ["CRO"] and res["ours_not_on_hl"] == ["QNT"]
    txt = u.render(res, 3)
    assert "#8 DOGE" in txt and "QNT" in txt and "CRO (#30)" in txt
