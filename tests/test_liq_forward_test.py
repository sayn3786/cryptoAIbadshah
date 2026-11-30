import random
from datetime import datetime, timedelta, timezone

import liq_forward_test as lf

H = 3_600_000


def walk(seed, hours, start_ms, px=100.0):
    r = random.Random(seed)
    out = []
    for k in range(hours):
        o = px
        px *= 1 + r.gauss(0, 0.006)
        out.append({"timestamp": start_ms + k * H, "open": o, "high": max(o, px) * 1.002,
                    "low": min(o, px) * 0.998, "close": px})
    return out


def snaps_for(h1, days, seed):
    r = random.Random(seed)
    start = datetime(2026, 11, 21, tzinfo=timezone.utc)
    out = []
    for k in range(days):
        date = (start + timedelta(days=k)).strftime("%Y-%m-%d")
        t0 = lf._day_ms(date)
        coins = {}
        for sym, bars in h1.items():
            p = next((b["close"] for b in bars if b["timestamp"] >= t0), None)
            if p is None:
                continue
            coins[sym] = {"above": [{"px": p * (1 + r.uniform(.01, .08)), "pct": 5, "usd": r.uniform(1, 9) * 1e6}],
                          "below": [{"px": p * (1 - r.uniform(.01, .08)), "pct": -5, "usd": r.uniform(1, 9) * 1e6}]}
        out.append({"date": date, "coins": coins})
    return out


def test_not_ready_and_random_has_no_magnet():
    start = lf._day_ms("2026-11-21")
    passes = 0
    for seed in range(4):
        h1 = {f"C{k}": walk(seed * 10 + k, 24 * 75, start) for k in range(12)}
        assert not lf.magnet(snaps_for(h1, 30, seed), h1)["ready"]
        m = lf.magnet(snaps_for(h1, 68, seed), h1)
        assert m["ready"] and all(v["n"] > 0 for v in m["halves"].values())
        passes += m["magnet"]
    assert passes == 0


def test_hunt_counts_reach_and_needs_30():
    start = lf._day_ms("2026-10-01")
    bars = walk(1, 24 * 80, start)
    ts = (start + 70 * 24 * H) // 1000
    px = bars[70 * 24]["close"]
    events = [{"ts": ts, "sym": "BTC", "side": "short", "liq": px * 1.01, "price": px, "dist_pct": 1.0}]
    h = lf.hunt(events, {"BTC": bars})
    assert h["settled"] == 1 and not h["hunted"] and 0 <= h["chance"] <= 100
    many = [dict(events[0], ts=ts + k * 3600) for k in range(40)]
    h2 = lf.hunt(many, {"BTC": bars})
    assert h2["settled"] >= 30 and h2["z"] is not None


def test_render_both_not_ready():
    text = lf.render_telegram({"days": 9, "ready": False, "halves": {}, "magnet": False},
                              {"events": 0, "settled": 0, "hunted": False})
    assert "9 of 60 days" in text and "0 of 30" in text
