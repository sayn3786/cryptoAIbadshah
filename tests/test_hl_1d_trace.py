import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import hl_1d_trace as tr  # noqa: E402

H = 3_600_000


def _c(t, h, l):
    return {"t": t, "h": str(h), "l": str(l)}


def test_short_stop_hit_before_our_order_is_read_as_such():
    pub, placed = 0, 10 * H
    candles = [_c(0, 0.0215, 0.0210), _c(H, 0.0221, 0.0214), _c(2 * H, 0.0232, 0.0220),   # entry then stop
               _c(10 * H, 0.0213, 0.0205), _c(11 * H, 0.0210, 0.0200)]
    trade = {"direction": "SHORT", "entry": 0.021984, "sl": 0.0230, "placed_ms": placed, "state": "cancelled",
             "reason": "tracker sl_hit", "closed_ms": 12 * H}
    sig = {"generated_at": pub, "status": "SL_HIT", "entry_price": 0.021984, "stop_loss": 0.0230}
    a = tr.analyse(trade, sig, candles)
    assert a["entry_hit_since_pub"] == H and a["stop_hit_since_pub"] == 2 * H
    assert a["entry_hit_after_order"] is None and a["stop_hit_after_order"] is None
    t = tr.render("KAS", "mainnet", trade, sig, a)
    assert "BEFORE our order was placed" in t and "stop was reached BEFORE our order went in" in t


def test_after_tp1_path_for_a_closed_short():
    H = tr.HOUR_MS
    c = lambda k, h, l: {"t": (100 + k) * H, "h": h, "l": l}     # noqa: E731
    candles = [c(0, 7.6, 7.5), c(1, 7.55, 7.2), c(2, 7.3, 7.1), c(3, 7.35, 7.2), c(4, 7.4, 7.25)]
    trade = {"direction": "SHORT", "entry": 7.568, "fill_px": 7.568, "sl": 8.0, "tps": [7.25, 6.9, 6.5],
             "filled_ms": 100 * H, "closed_ms": 105 * H, "state": "closed", "placed_ms": 100 * H}
    a = tr.after_tp1(trade, candles, short=True)
    assert a["tp1_hit"] == 101 * H and a["back_to_entry"] is None and a["worst_after_tp1"] == 7.55
    text = tr.render("LINK", "mainnet", trade, None, tr.analyse(trade, None, candles))
    assert "did NOT come back to our entry" in text and "TP1 7.25 printed" in text
