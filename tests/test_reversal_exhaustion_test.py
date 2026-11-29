import reversal_exhaustion_test as rx

D = 86_400_000


def candles(closes):
    return [{"timestamp": i * D, "open": c, "high": c, "low": c, "close": c} for i, c in enumerate(closes)]


def test_tag_oversold_before_a_bearish_break():
    closes = [100.0] * 30 + [100 - 3 * k for k in range(1, 11)] + [72, 73, 74]   # a slide: RSI deeply oversold
    c = candles(closes)
    ev = [{"ts": c[-1]["timestamp"], "direction": "bearish"}, {"ts": c[-1]["timestamp"], "direction": "bullish"}]
    rx.tag(ev, c, "4H")
    assert ev[0]["exhausted"] is True and ev[1]["exhausted"] is False


def test_tag_neutral_rsi_is_not_exhausted():
    closes = [100 + (1 if k % 2 else -1) for k in range(60)]
    c = candles(closes)
    ev = [{"ts": c[-1]["timestamp"], "direction": "bearish"}]
    rx.tag(ev, c, "4H")
    assert ev[0]["exhausted"] is False


def _ev(i, ex, r, res="target"):
    return {"ts": i, "tf": "1D", "symbol": "X", "direction": "bearish", "result": res, "r": r, "chance": 0.5,
            "bars": 3, "exhausted": ex}


def test_half_and_z():
    evs = [_ev(i, True, -1.0 if i % 3 else 1.0, "stop" if i % 3 else "target") for i in range(60)]
    evs += [_ev(100 + i, False, 1.0 if i % 3 else -1.0, "target" if i % 3 else "stop") for i in range(200)]
    h = rx.half(evs)
    assert h["exhausted"]["resolved"] == 60 and h["z"] < -2


def test_render_empty():
    assert "no events" in rx.render_telegram({"halves": {}})
