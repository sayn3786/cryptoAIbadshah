import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import orderflow as of                                                # noqa: E402
import orderflow_record as rec                                        # noqa: E402

M = of.MINUTE_MS


def test_imbalance():
    bids, asks = [(99.0, 2.0), (98.0, 1.0)], [(101.0, 1.0)]
    assert of.imbalance(bids, asks) == round((296 - 101) / 397, 4)
    assert of.imbalance(bids, asks, 100.0, 0.0105) == round((198 - 101) / 299, 4)
    assert of.imbalance([], []) is None


def test_minutes_fold_book_and_trades():
    m = of.Minutes("BTC")
    m.on_book(10, [(99.0, 1.0)], [(101.0, 1.0)])
    m.on_trade(20, "B", 101.0, 2.0)
    m.on_trade(30, "A", 99.0, 1.0)
    m.on_book(M + 5, [(100.0, 3.0)], [(102.0, 1.0)])         # next minute: closes minute 0
    m.on_trade(3 * M + 1, "B", 102.0, 1.0)                    # skips a quiet minute
    rows = m.finish(4 * M)
    assert rows[0] == [0, 100.0, -0.01, None, 202, 99]          # $99 bid vs $101 ask
    assert rows[1][0] == M and rows[1][1] == 101.0 and rows[1][4:] == [0, 0]
    assert rows[2][0] == 2 * M and rows[2][4:] == [0, 0]
    assert rows[3][0] == 3 * M and rows[3][4] == 102


def test_pack_roundtrip_and_candles():
    rows = [[k * M, 100.0 + k, 0.1, None, 10, 5] for k in range(31)]
    assert of.unpack(of.pack({"BTC": rows})) == {"BTC": rows}
    c = of.candles15(rows)
    assert [x["t_close"] for x in c] == [15 * M, 30 * M]
    assert abs(c[0]["flow"] - 75 / 225) < 1e-12 and c[0]["mid"] == 114.0
    assert of.candles15([r for r in rows if r[0] != 3 * M])[0]["t_close"] == 30 * M   # gap: dropped


def test_handle_routes_messages():
    mins = {"ETH": of.Minutes("ETH")}
    rec.handle(mins, {"channel": "l2Book", "data": {"coin": "ETH", "time": 5,
                                                     "levels": [[{"px": "10", "sz": "1"}], [{"px": "11", "sz": "1"}]]}})
    rec.handle(mins, {"channel": "trades", "data": [{"coin": "ETH", "time": 6, "side": "A", "px": "10", "sz": "2"},
                                                    {"coin": "DOGE", "time": 6, "side": "A", "px": "1", "sz": "1"}]})
    rows = mins["ETH"].finish(M)
    assert rows == [[0, 10.5, round(-1 / 21, 4), None, 0, 20]]


def test_log_endpoints_store_and_serve(monkeypatch):
    import app as appmod
    import kv
    store = {}
    monkeypatch.setattr(kv, "get_value", lambda k: store.get(k))
    monkeypatch.setattr(kv, "set_value", lambda k, v, ttl_seconds=0: store.__setitem__(k, v) or True)
    monkeypatch.setattr(appmod, "_internal_auth_ok", lambda: True)
    c = appmod.app.test_client()
    data = of.pack({"BTC": [[0, 1.0, 0.0, None, 1, 1]]})
    assert c.post("/api/orderflow/log", json={"date": "2026-12-07", "start": 1, "end": 2, "data": data}).json["ok"]
    assert c.post("/api/orderflow/log", json={"date": "2026-12-07", "start": 5, "end": 9, "data": data}).json["sessions"] == 2
    assert c.post("/api/orderflow/log", json={"date": "bad", "start": 1, "end": 2, "data": data}).status_code == 400
    got = c.get("/api/orderflow/log?date=2026-12-07").json
    assert [s["start"] for s in got["sessions"]] == [1, 5] and of.unpack(got["sessions"][0]["data"])["BTC"]


def test_log_endpoints_need_the_token(monkeypatch):
    import app as appmod
    monkeypatch.setattr(appmod, "_internal_auth_ok", lambda: False)
    c = appmod.app.test_client()
    assert c.get("/api/orderflow/log").status_code == 401
    assert c.post("/api/orderflow/log", json={}).status_code == 401
