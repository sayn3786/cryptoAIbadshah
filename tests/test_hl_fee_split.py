import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import hl_1d_report as rep                                            # noqa: E402
import hl_account as ha                                               # noqa: E402

FILLS = [
    {"time": 100, "px": "10", "sz": "10", "fee": "0.015", "crossed": False, "dir": "Open Long"},
    {"time": 200, "px": "11", "sz": "5", "fee": "0.008", "crossed": False, "dir": "Close Long"},
    {"time": 300, "px": "9", "sz": "5", "fee": "0.02", "crossed": True, "dir": "Close Long"},
    {"time": 50, "px": "10", "sz": "10", "fee": "9", "crossed": True, "dir": "Open Short"},   # too old
]


def test_fee_split_maker_taker_and_legs():
    f = ha.fee_split(FILLS, since_ms=100)
    assert f["fills"] == 3 and f["notional_usd"] == 200.0 and abs(f["fees_usd"] - 0.043) < 1e-9
    assert f["maker"]["fills"] == 2 and abs(f["maker"]["fees_usd"] - 0.023) < 1e-9
    assert f["taker"] == {"fills": 1, "notional_usd": 45.0, "fees_usd": 0.02}
    assert f["opens"] == {"fills": 1, "taker": 0} and f["closes"] == {"fills": 2, "taker": 1}
    assert f["fee_pct"] == round(100 * 0.043 / 200, 4)


def test_fee_split_empty():
    f = ha.fee_split([], 0)
    assert f["fills"] == 0 and f["fee_pct"] is None


def test_report_shows_the_fee_line():
    d = {"trades": [], "live": {"closed_days": 30, "fees": ha.fee_split(FILLS, 100), "balance": {}}}
    txt = rep.render_telegram(d)
    assert "Fees (30 days): $0.04 on $200 traded" in txt
    assert "entries crossing the book 0/1" in txt and "exits at market / stop 1/2" in txt
    assert "Fees (" not in rep.render_telegram({"trades": [], "live": {"fees": ha.fee_split([], 0)}})
