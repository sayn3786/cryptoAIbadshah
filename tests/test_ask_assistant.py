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
