import random
from datetime import datetime, timedelta, timezone

import flow_forward_test as ff

D = 86_400_000


def date(i):
    return (datetime(2026, 11, 4, tzinfo=timezone.utc) + timedelta(days=i)).strftime("%Y-%m-%d")


def synth(n_days, seed=1, coins=30):
    r = random.Random(seed)
    closes = {f"C{k}": {} for k in range(coins)}
    start = ff._ms(date(0)) - 10 * D
    px = {s: 100.0 for s in closes}
    for i in range(n_days + 20):
        for s in closes:
            px[s] *= 1 + r.gauss(0, 0.04)
            closes[s][start + i * D] = px[s]
    days = []
    for i in range(n_days):
        coins_ = {s: {"oi_change_pct": r.gauss(0, 10), "liq_longs_usd": r.lognormvariate(14, 1.2),
                      "liq_shorts_usd": r.lognormvariate(14, 1.2)} for s in closes}
        days.append({"date": date(i), "coins": coins_})
    return days, closes


def test_not_ready_under_60_days():
    days, closes = synth(30)
    res = ff.run(days, closes)
    assert not res["ready"] and "Not enough data yet" in ff.render_telegram(res)


def test_random_data_finds_no_edge():
    passes = 0
    for seed in range(6):
        days, closes = synth(70, seed)
        res = ff.run(days, closes)
        assert res["ready"] and res["n_events"] > 0
        passes += sum(res["kinds"][k]["edge"] for k in ff.KINDS)
    assert passes == 0
    assert "verdict" in ff.render_telegram(res)


def test_cascade_needs_history_and_size():
    closes = {"A": {}}
    days = []
    for i in range(10):
        closes["A"][ff._ms(date(i)) - D] = 100.0
        closes["A"][ff._ms(date(i)) - 4 * D] = 100.0
        days.append({"date": date(i), "coins": {"A": {"liq_longs_usd": 2_000_000.0 if i == 9 else 500_000.0}}})
    ev = ff.events(days, closes)
    assert [(e["kind"], e["direction"]) for e in ev] == [("liq cascade", "LONG")]


def test_flush_direction_follows_the_move():
    closes = {"A": {}}
    d0 = ff._ms(date(0)) - D
    closes["A"][d0], closes["A"][d0 - 3 * D] = 90.0, 100.0          # -10% over 3 days
    ev = ff.events([{"date": date(0), "coins": {"A": {"oi_change_pct": -20.0}}}], closes)
    assert ev and ev[0]["kind"] == "OI flush" and ev[0]["direction"] == "LONG"


def test_whales_nearest_big_positions_first():
    import hl_liq_levels as hq
    book = {"0xaaa": [0, [["BTC", 10.0, 58000.0, 59500.0, 50_000_000],     # long, 2.5% away
                          ["BTC", -5.0, 60500.0, 59000.0, 20_000_000],    # short, 1.7% away
                          ["BTC", 8.0, 57000.0, 59500.0, 40_000_000]]],   # long, 4.2% away: beyond 3%
            "0xbbb": [0, [["BTC", 1.0, 59000.0, 59400.0, 5_000_000],      # under $10M
                          ["ETH", 1.0, 3100.0, 2900.0, 30_000_000]]]}     # long liq ABOVE price: stale
    w = hq.whales(book, {"BTC": 59500.0, "ETH": 3000.0})
    assert [x["side"] for x in w["BTC"]] == ["short", "long"]
    assert w["BTC"][0]["dist_pct"] < 2 and "ETH" not in w
