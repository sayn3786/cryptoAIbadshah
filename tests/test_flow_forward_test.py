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


def test_whale_alerts_once_and_seeded_quietly(monkeypatch):
    import app
    import kv
    store = set()

    def claim(k, ttl_seconds=None):
        if k in store:
            return False
        store.add(k)
        return True
    monkeypatch.setattr(kv, "claim", claim)
    sent = []
    wm = {"BTC": [{"side": "short", "usd": 20_000_000, "entry": 59000.0, "liq": 60500.0, "dist_pct": 1.7,
                   "wallet": "0x1f25aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaf925"}]}
    assert app._hlliq_whale_alerts(wm, send=sent.append) == 0 and not sent        # first run: record only
    wm2 = {"BTC": wm["BTC"] + [{"side": "long", "usd": 50_000_000, "entry": 59500.0, "liq": 58000.0,
                                "dist_pct": 2.5, "wallet": "0xbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"}]}
    assert app._hlliq_whale_alerts(wm2, send=sent.append) == 1                    # only the new one
    assert len(sent) == 1 and "BTC LONG $50.0M" in sent[0] and "2.5% away" in sent[0]
    assert app._hlliq_whale_alerts(wm2, send=sent.append) == 0                    # not again


def test_whale_alert_shows_leverage_account_and_pnl():
    import hl_liq_levels as hq
    st = {"marginSummary": {"accountValue": "2286057.7"},
          "assetPositions": [{"position": {"coin": "BTC", "szi": "-1500", "liquidationPx": "60322",
                                           "entryPx": "59892", "positionValue": "89100000",
                                           "leverage": {"type": "cross", "value": 40},
                                           "unrealizedPnl": "-120345.6"}},
                             {"position": {"coin": "ETH", "szi": "10", "liquidationPx": "1500", "entryPx": "1675",
                                           "positionValue": "16750", "leverage": {"type": "cross", "value": 5}}}]}
    rows = hq.positions_of(st, ["BTC", "ETH"])
    assert len(rows[0]) == 9 and len(rows[1]) == 5          # extras only on whale-sized rows
    w = hq.whales({"0x1f25aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaf925": [0, rows]}, {"BTC": 59500.0, "ETH": 1680.0})
    text = hq.whale_note("BTC", w["BTC"][0])
    assert "leverage 40x cross · account value $2.3M · unrealized P&L −$120K" in text
    old_row = {"0xold0000000000000000000000000000000000000": [0, [["BTC", -1500.0, 60322.0, 59892.0, 89_100_000]]]}
    old_text = hq.whale_note("BTC", hq.whales(old_row, {"BTC": 59500.0})["BTC"][0])
    assert "x cross" not in old_text and "account value" not in old_text   # old rows still work
    assert "hypurrscan.io/address/" in text and "hyperdash.info/trader/" in text


def test_swiftedge_net_imbalance():
    import swiftedge as se
    im = se.imbalance(1.22e9, 1.04e9, 312)
    assert im["lean"] == "buy" and round(im["net_usd"]) == 180_000_000 and not im["strong"]
    assert round(im["avg_usd"] / 1e6, 1) == 7.2
    strong = se.imbalance(0.8e9, 1.1e9)
    assert strong["lean"] == "sell" and strong["strong"] and "avg_usd" not in strong
    assert "net −$300.0M selling (+37.5% ⚡)" in se.imbalance_text(0.8e9, 1.1e9)
    assert se.imbalance(None, 1.0) is None


def test_edge_check_watches_btc_wild_without_flagging():
    import edge_check as ec
    rows = {"calm": {"n": 100, "avg_r": 0.1}, "normal": {"n": 80, "avg_r": 0.08},
            "wild": {"n": 50, "avg_r": -0.05, "win_pct": 48, "z": -2.3}}
    assert ec.grade_wild(rows)["status"] == "worse"
    rows["wild"] = {"n": 50, "avg_r": 0.0, "z": -1.0}
    assert ec.grade_wild(rows)["status"] == "lagging"
    rows["wild"] = {"n": 10, "avg_r": -1.0, "z": -3.0}
    assert ec.grade_wild(rows)["status"] == "too few"
    edges = {"👀 watch: 1D picks when BTC is wild": {"recent": {"status": "worse"}, "prior": {"status": "worse"}}}
    assert ec.flagged(edges) == []                      # a watch is never flagged for removal


def test_whale_follow_opened_closed_flipped_and_first_read_silent(monkeypatch):
    import app
    import hl_liq_levels as hq
    a = "0x1f250df59a777d61cb8bd043c12970f3afe4f925"

    def state(*pos):
        return {"assetPositions": [{"position": {"coin": c, "szi": str(sz), "positionValue": str(v), "entryPx": str(e),
                                                 "liquidationPx": str(lq), "leverage": {"type": "cross", "value": lv}}}
                                   for c, sz, v, e, lq, lv in pos]}
    reads = iter([state(("BTC", -1464, 87_700_000, 59892, 60348, 40)),          # first read: silent
                  state(("BTC", 760, 45_200_000, 59380, 57050, 25), ("ETH", 2, 50_000, 3000, 2000, 5)),   # flip
                  state()])                                                       # closed
    store = {}
    monkeypatch.setattr(app, "_hlliq_get", lambda k, d: store.get(k, d))
    monkeypatch.setattr(app, "_hlliq_set", lambda k, v, ttl=None: store.__setitem__(k, v))
    sent = []
    post = lambda body: next(reads)     # noqa: E731
    r1 = app._hlliq_whale_follow({}, {"BTC": 59400.0}, post, ["BTC", "ETH"], send=sent.append)
    assert r1["followed"] >= 1 and r1["moves"] == 0 and not sent
    r2 = app._hlliq_whale_follow({}, {"BTC": 59400.0}, post, ["BTC", "ETH"], send=sent.append)
    assert r2["moves"] == 1 and "FLIPPED BTC: closed SHORT $87.7M" in sent[0] and "now BTC LONG $45.2M · 25x cross" in sent[0]
    assert "≈ +$720K at ~$59,400" in sent[0]                       # (59400 - 59892) * -1464 ≈ +$720K
    r3 = app._hlliq_whale_follow({}, {"BTC": 59000.0}, post, ["BTC", "ETH"], send=sent.append)
    assert r3["moves"] == 1 and "CLOSED BTC LONG $45.2M" in sent[1]
    assert len(store["whale_follow_events"]) == 2 and a in store["whale_follow"]
    assert hq.follow_diff({}, {"SOL": {"side": "long", "usd": 2e7, "szi": 1, "entry": 1}}, {})[0]["kind"] == "opened"


def test_whale_follow_tick_once_per_two_minute_slot(monkeypatch):
    import app
    import kv
    claimed = set()

    def claim(k, ttl_seconds=None):
        if k in claimed:
            return False
        claimed.add(k)
        return True
    monkeypatch.setattr(kv, "claim", claim)
    calls = []
    monkeypatch.setattr(app, "_hlliq_whale_follow", lambda w, mids, post, known: calls.append(mids) or {"followed": 1, "moves": 0})
    monkeypatch.setattr(app, "_hlliq_get", lambda k, d: d)
    post = lambda body: {"BTC": "59400"}     # noqa: E731
    assert app._whale_follow_tick(1_000_020, post=post)["ran"]
    assert app._whale_follow_tick(1_000_050, post=post)["reason"] == "SLOT_TAKEN"   # same 2-minute slot
    assert app._whale_follow_tick(1_000_140, post=post)["ran"]                      # the next slot
    assert calls[0]["BTC"] == 59400.0 and len(calls) == 2


def test_whales_under_20m_logged_not_alerted(monkeypatch):
    import app
    import kv
    keys = set()
    monkeypatch.setattr(kv, "claim", lambda k, ttl_seconds=None: not (k in keys or keys.add(k)))
    store = {}
    monkeypatch.setattr(app, "_hlliq_get", lambda k, d: store.get(k, d))
    monkeypatch.setattr(app, "_hlliq_set", lambda k, v, ttl=None: store.__setitem__(k, v))
    sent = []
    assert app._hlliq_whale_alerts({}, send=sent.append) == 0                          # first run seeds
    small = {"side": "short", "usd": 15_000_000, "entry": 59000.0, "liq": 60500.0, "dist_pct": 1.7,
             "wallet": "0xcccccccccccccccccccccccccccccccccccccccc"}
    big = {**small, "usd": 25_000_000, "wallet": "0xdddddddddddddddddddddddddddddddddddddddd"}
    assert app._hlliq_whale_alerts({"BTC": [small, big]}, send=sent.append) == 1
    assert len(sent) == 1 and "$25.0M" in sent[0]
    assert {e["usd"] for e in store["whale_events"]} == {15_000_000, 25_000_000}       # both kept for the test


def test_follow_alerts_only_20m_moves(monkeypatch):
    import app
    a = "0x1f250df59a777d61cb8bd043c12970f3afe4f925"

    def state(*pos):
        return {"assetPositions": [{"position": {"coin": c, "szi": str(sz), "positionValue": str(v),
                                                 "entryPx": "100", "liquidationPx": "50",
                                                 "leverage": {"type": "cross", "value": 5}}} for c, sz, v in pos]}
    reads = iter([state(), state(("SOL", 1, 12_000_000)), state(("SOL", 1, 12_000_000), ("BTC", 1, 30_000_000))])
    store = {}
    monkeypatch.setattr(app, "_hlliq_get", lambda k, d: store.get(k, d))
    monkeypatch.setattr(app, "_hlliq_set", lambda k, v, ttl=None: store.__setitem__(k, v))
    sent = []
    for _ in range(3):
        app._hlliq_whale_follow({}, {}, lambda b: next(reads), ["BTC", "SOL"], send=sent.append)
    assert len(sent) == 1 and "OPENED BTC LONG $30.0M" in sent[0]
    assert len(store["whale_follow_events"]) == 2 and a in store["whale_follow"]   # the $12M one is logged
