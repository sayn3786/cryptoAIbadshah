import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import ask_assistant as aa                                            # noqa: E402

NAMES = {"LINK": "Chainlink", "TAO": "Bittensor", "BTC": "Bitcoin"}


def test_coins_in_by_ticker_or_name():
    syms = ["BTC", "LINK", "TAO", "SOL"]
    assert aa.coins_in("How is my LINK trade doing?", syms, NAMES) == ["LINK"]
    assert aa.coins_in("what about bittensor and bitcoin", syms, NAMES) == ["BTC", "TAO"]
    assert aa.coins_in("how's the book", syms, NAMES) == []
    assert aa.coins_in("btc link tao sol", syms, NAMES) == ["BTC", "LINK"]          # at most 2


def test_history_is_capped_and_cleaned():
    h = [{"q": "a", "a": "b"}] * 5 + [{"q": 1}, "x"]
    assert aa.clean_history(h) == [{"q": "a", "a": "b"}]


def test_messages_carry_history_then_snapshot_and_question():
    msgs = aa.build_messages("How is TAO?", {"open_positions": [{"coin": "TAO"}]}, [{"q": "hi", "a": "hello"}])
    assert [m["role"] for m in msgs] == ["user", "assistant", "user"]
    assert '"coin":"TAO"' in msgs[-1]["content"] and msgs[-1]["content"].endswith("Question: How is TAO?")


class FakeClient:
    def __init__(self, stop="end_turn", text="TAO is up 1.3 percent."):
        self.seen = {}
        resp = SimpleNamespace(stop_reason=stop, content=[SimpleNamespace(type="thinking"),
                                                          SimpleNamespace(type="text", text=text)])
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=lambda **kw: self.seen.update(kw) or resp))


def test_answer_calls_claude_with_fallbacks_and_low_effort():
    c = FakeClient()
    assert aa.answer("How is TAO?", {"x": 1}, client=c) == "TAO is up 1.3 percent."
    assert c.seen["model"] == "claude-opus-5-5" and c.seen["output_config"] == {"effort": "low"}
    assert c.seen["fallbacks"] == "default" and c.seen["betas"] == ["server-side-fallback-2026-07-01"]
    assert "Use ONLY the snapshot" in c.seen["system"]


def test_answer_handles_a_refusal():
    assert "can't answer" in aa.answer("?", {}, client=FakeClient(stop="refusal", text=""))


def test_endpoints(monkeypatch):
    import app as appmod
    c = appmod.app.test_client()
    assert c.post("/api/ask", json={"question": "hi"}).status_code in (401, 403)
    book = {"net": "mainnet", "address": "", "key": "", "tag": "t", "kv": "k", "conf": {"risk_usd": 11},
            "gate": {"mode": "on"}}
    monkeypatch.setattr(appmod, "_book_for_request", lambda net: (book, None))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert c.post("/api/ask", json={"question": "hi"}).status_code == 503
    assert c.post("/api/ask", json={"question": " "}).status_code == 400
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setattr(appmod, "_ask_snapshot", lambda b, q: {"q": q})
    seen = {}
    monkeypatch.setattr(aa, "answer", lambda q, snap, hist: seen.update(q=q, snap=snap, hist=hist) or "All good.")
    d = c.post("/api/ask", json={"question": "How is LINK?", "history": [{"q": "a", "a": "b"}]}).json
    assert d["answer"] == "All good." and seen["snap"] == {"q": "How is LINK?"} and seen["hist"] == [{"q": "a", "a": "b"}]
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    assert c.post("/api/speak", json={"text": "hello"}).status_code == 204


def test_snapshot_shape(monkeypatch):
    import app as appmod
    from datetime import datetime, timezone
    book = {"net": "mainnet", "address": "", "key": "", "tag": "t", "kv": "k", "conf": {"risk_usd": 11},
            "gate": {"mode": "on"}}
    monkeypatch.setattr(appmod, "_insight_data", lambda b: {
        "now": datetime(2026, 12, 9, tzinfo=timezone.utc), "btc_chg": -1.234, "blocked": None, "last": {"skipped": {"QNT": "NOT_ON_HYPERLIQUID"}},
        "picks": [{"symbol": "LINK", "direction": "SHORT", "strength": 70, "entry": 7.6, "sl": 8.5, "tp_targets": [7.1]}],
        "positions": [{"coin": "LINK", "side": "short", "entry_px": 7.657, "mark_px": 7.2, "size": 3.0,
                       "tp_all_px": [7.0859], "tp_dist_pct": -1.3, "sl_dist_pct": 18.5}],
        "book": {"s1": {"coin": "LINK", "state": "open", "size": 3.0, "tps": [7.0859, 4.5469], "filled_ms": 0}}})
    monkeypatch.setattr(appmod, "get_analysis", lambda s, tf: (_ for _ in ()).throw(RuntimeError("x")))
    snap = appmod._ask_snapshot(book, "how is chainlink")
    assert snap["btc_last_daily_close_change_pct"] == -1.23 and snap["settings"]["risk_usd"] == 11
    assert snap["open_positions"][0]["coin"] == "LINK" and snap["open_positions"][0]["tp1_hit"] is False
    assert snap["last_run_skipped"] == {"QNT": "NOT_ON_HYPERLIQUID"}
    assert snap["coins_asked_about"]["LINK"] == {"error": "analysis unavailable"}


def test_haiku_is_called_without_fallbacks(monkeypatch):
    monkeypatch.setenv("ASK_MODEL", "claude-haiku-5-5")
    c = FakeClient()
    aa.answer("q", {}, client=c)
    assert c.seen["model"] == "claude-haiku-5-5" and "fallbacks" not in c.seen and "betas" not in c.seen


SNAP = {"now": "2026-12-09 10:00 UTC", "settings": {"risk_usd": 11, "daily_loss_usd": 33},
        "btc_last_daily_close_change_pct": -1.23,
        "today_1d_picks": [{"symbol": "LINK", "direction": "SHORT", "strength": 70}],
        "open_positions": [{"coin": "TAO", "side": "short", "entry": 149.98, "mark": 148.1, "move_pct": 1.25,
                            "open_pnl_usd": 0.15, "stop": 149.98, "stop_dist_pct": 1.24, "next_target_dist_pct": -10.8,
                            "tp1_hit": False, "held_hours": 2.0}],
        "recent_closed": [], "record": {"traded": 10, "closed": 0, "win_pct": None, "pnl_usd": 0},
        "last_run_skipped": {"QNT": "NOT_ON_HYPERLIQUID"},
        "coins_asked_about": {"TAO": {"price": 148.1, "signal_1d": {"direction": "SHORT", "strength": 66},
                                      "pattern_alignment": "Lower timeframes only: down"}}}


def test_compact_context_for_the_small_model():
    t = aa.compact_context(SNAP)
    assert "risk 11 dollars per trade" in t and "Bitcoin last daily close: -1.23 percent." in t
    assert "LINK SHORT strength 70" in t
    assert "- TAO SHORT: entry 150, price 148.1" in t and "(1.24 percent away)" in t and "next target 10.8 percent away" in t
    assert "Last run skipped: QNT NOT_ON_HYPERLIQUID." in t
    assert "TAO: price 148.1, 1D signal SHORT strength 66, patterns: Lower timeframes only: down." in t
    big = dict(SNAP, open_positions=SNAP["open_positions"] * 200)
    assert len(aa.compact_context(big)) == aa.MAX_CONTEXT_CHARS


def test_context_endpoint_calls_no_ai(monkeypatch):
    import app as appmod
    c = appmod.app.test_client()
    assert c.get("/api/ask/context?q=x").status_code in (401, 403)
    book = {"net": "mainnet", "address": "", "key": "", "tag": "t", "kv": "k", "conf": {}, "gate": {}}
    monkeypatch.setattr(appmod, "_book_for_request", lambda net: (book, None))
    monkeypatch.setattr(appmod, "_ask_snapshot", lambda b, q: SNAP)
    monkeypatch.setattr(aa, "answer", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no cloud AI here")))
    d = c.get("/api/ask/context?q=how%20is%20tao").json
    assert d["system"] == aa.SYSTEM_SMALL and "TAO SHORT" in d["context"]


def test_private_context_has_the_whole_1d_close():
    snap = dict(SNAP, close_day="2026-12-09",
                today_1d_picks=[{"symbol": "LINK", "direction": "SHORT", "strength": 70, "entry": 13.2, "stop": 14.1,
                                 "targets": [12.5, 11.8, 11.0], "rr": 2.4}],
                not_picked_1d={"BTC": "LOW_STRENGTH 48", "QNT": "NO_DATA"},
                coins_asked_about={"TAO": {"price": 148.1, "close_1d": "LOW_STRENGTH 55",
                                           "pattern_alignment": "mixed",
                                           "signal_1d": {"direction": "SHORT", "strength": 55, "entry": 150,
                                                         "stop": 160, "targets": [140], "reasons": ["Below EMA50"]}}})
    t = aa.compact_context(snap)
    assert "Today's 1D close picks (2026-12-09): LINK SHORT strength 70 entry 13.2 stop 14.1" in t
    assert "targets 12.5, 11.8, 11 reward to risk 2.4" in t
    assert "Other coins at the 1D close" in t and "BTC LOW_STRENGTH 48; QNT NO_DATA." in t
    assert "At the 1D close: LOW_STRENGTH 55. Why: Below EMA50." in t
    assert t.index("TAO: price") < t.index("Other coins at the 1D close")
    assert "no picks" in aa.compact_context(dict(SNAP, close_day="2026-12-09", today_1d_picks=[]))
