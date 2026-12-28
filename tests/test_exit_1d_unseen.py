import exit_1d_unseen_test as x

H = x.HOUR_MS


def _c(ts, lo, hi, cl=None):
    return {"timestamp": ts, "open": (lo + hi) / 2, "high": hi, "low": lo,
            "close": cl if cl is not None else (lo + hi) / 2}


def _bars(path):
    # fill on the first bar, then the given (lo, hi) bars, padded flat to the 7-day hold
    bars = [_c(0, 99.5, 100.5)] + [_c((k + 1) * H, lo, hi) for k, (lo, hi) in enumerate(path)]
    while len(bars) < x.bt.FILL_H + x.bt.HOLD_H + 1:
        bars.append(_c(len(bars) * H, 100.4, 100.6))
    return bars


def test_plans_after_tp1_then_reversal():
    # long 100, stop 96, TPs 102 / 104 / 106: TP1, back below the start, down through the stop
    bars = _bars([(100.5, 102.2), (99.0, 101.0), (95.0, 99.5)])
    r = x.walk_all("LONG", 100, 96, [102, 104, 106], bars, weak=False)
    rr = {k: v["r"] for k, v in r.items()}
    assert rr["O"] > rr["H"] > rr["A"] > rr["C"]          # O banks 0.5R; H 0.25R; A a sixth; C stops
    assert rr["B"] < rr["A"] and rr["W"] == rr["A"]
    assert x.walk_all("LONG", 100, 96, [102, 104, 106], bars, weak=True)["W"]["r"] == rr["O"]


def test_half_eval_needs_gap_and_ratio():
    def ev(ts, a, o):
        base = {v: {"result": "stop", "r": a, "hours": 1} for v in x.PLANS}
        base["O"] = {"result": "target", "r": o, "hours": 1}
        return {"ts": ts, "direction": "LONG", "weak": False, **base}
    evs = [ev(i * 86_400_000, -0.1 if i % 2 else 0.2, 0.3 if i % 2 == 0 else -0.05) for i in range(10)]
    h = x.half_eval(evs)
    assert h["ok"]["O"] is True and h["ok"]["B"] is False and h["longs"] == 10


def test_run_empty_is_safe():
    res = x.run({}, {}, log=lambda m: None)
    assert res["adopt"] is None and "no plan beats A" in x.render_telegram(res)
