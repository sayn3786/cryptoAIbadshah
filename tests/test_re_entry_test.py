import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import re_entry_test as t                                             # noqa: E402

DAY, H = t.DAY_MS, t.HOUR


def _ev(sym, day, d="SHORT", r=1.0, result="target", tp_bars=(5, 9), end_h=30):
    ts = day * DAY
    w = {"result": result, "r": r, "bars": 10, "tp_bars": list(tp_bars)} if r is not None else {"result": "not_filled"}
    return {"symbol": sym, "ts": ts, "direction": d, "strength": 70, "end": ts + DAY + end_h * H, t.KEY: w}


def test_rules():
    prev = _ev("A", 10, end_h=10)                       # closed 10h after its order, i.e. day 11 + 10h
    nxt = _ev("A", 11)                                   # ordered day 12: 14h after the close
    assert t.blocks("R1", prev, nxt) and t.blocks("R2", prev, nxt) and t.blocks("R3", prev, nxt)
    assert not t.blocks("R4", prev, nxt)                 # it was a winner
    assert not t.blocks("R1", prev, _ev("A", 12))        # 38h later: R1 no, R2 yes
    assert t.blocks("R2", prev, _ev("A", 12))
    assert not t.blocks("R2", prev, _ev("A", 11, "LONG"))  # other direction is free
    stop = _ev("A", 10, r=-1.0, result="stop", tp_bars=(), end_h=10)
    assert t.blocks("R4", stop, nxt) and not t.blocks("R3", stop, nxt)
    assert not t.blocks("LIVE", prev, nxt)


def test_book_busy_coin_and_skips_free_the_coin():
    evs = [_ev("A", 10, end_h=10), _ev("A", 11), _ev("A", 12), _ev("A", 13, r=None)]
    live, sk = t.book(evs, "LIVE")
    # day 10 trade frees the coin at day 11 + 10h; day 11's order (day 12) is taken; it ends day 13 + 6h,
    # so day 12's order (day 13) is busy
    assert [e["ts"] // DAY for e in live] == [10, 11] and not sk
    kept, sk = t.book(evs, "R1")
    assert [e["ts"] // DAY for e in kept] == [10, 12] and [e["ts"] // DAY for e in sk] == [11]   # 38h later: free


def test_small_run_renders():
    import tp_ladder_test as tl
    evs = []
    for sym, m15 in t.s15.simulate15(1, coins=3, days=420).items():
        evs += t.scan(m15, sym, {}, signal_fn=tl.random_signal(1), h8_fn=t.er.random_h8(1))
    res = t.judge(evs)
    assert res["n"] > 0 and "Verdict" in t.render_telegram(res)
