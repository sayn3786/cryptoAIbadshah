import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import tracker_be_audit as t                                          # noqa: E402

H = t.HOUR_MS


def _sig(closed_h, hit_h=10, status="SL_HIT"):
    return {"id": 1, "symbol": "LINKUSDT", "timeframe": "1D", "direction": "SHORT", "status": status,
            "entry_price": "7.568", "closed_at": closed_h * H,
            "targets": [{"target_number": 1, "target_price": "7.0859", "hit_at": hit_h * H},
                        {"target_number": 2, "target_price": "5.47", "hit_at": None}]}


def test_bug_close_is_a_stop_dated_before_the_target():
    info = t.bug_close(_sig(closed_h=2))
    assert info == {"last_hit": 10 * H, "hits": 1, "next_tp": 5.47, "next_n": 2}
    assert t.bug_close(_sig(closed_h=12)) is None                     # a real stop after TP1
    assert t.bug_close(_sig(closed_h=2, status="TP_HIT")) is None


def test_after_path():
    s = _sig(closed_h=2)
    info = t.bug_close(s)
    c = lambda k, h, l: {"t": k * H, "h": h, "l": l}                  # noqa: E731
    assert t.after(s, info, [c(11, 7.2, 7.0), c(12, 7.6, 7.1)], 0) == {"outcome": "back to entry", "at": 12 * H}
    assert t.after(s, info, [c(11, 7.2, 5.4)], 0)["outcome"] == "TP2 reached"
    assert t.after(s, info, [c(11, 7.2, 7.0)], 99)["outcome"].startswith("still running")
    assert t.after(s, info, [], 0) == {"outcome": "no candles"}
    text = t.render([{"symbol": "LINK", "tf": "1D", "direction": "SHORT", "id": "1", "hits": 1, "last_hit": 10 * H,
                      "closed": 2 * H, "next": {"outcome": "still running (neither yet)"}}], 5,
                    [{"coin": "LINK", "direction": "SHORT", "closed_ms": 20 * H, "pnl_usd": 1.65, "r_mult": 0.55}])
    assert "closed by the bug" in text and "LINK SHORT closed" in text and "$+1.65 (+0.55R)" in text
