import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import insight_voice as iv                                            # noqa: E402


def test_close_text():
    picks = [{"symbol": "QNT", "direction": "SHORT", "strength": 66}, {"symbol": "LINK", "direction": "SHORT", "strength": 71},
             {"symbol": "DOGE", "direction": "LONG", "strength": 63}]
    t = iv.close_text(picks, -2.34, "9 December")
    assert t.startswith("Daily close, 9 December. Bitcoin closed the day down 2.3 percent.")
    assert "2 shorts: Q N T, Chainlink" in t and "1 long: Dogecoin" in t
    assert "The strongest is Chainlink short, at strength 71." in t
    assert "no 1 D picks" in iv.close_text([], None, "9 December")


def test_book_text_reads_targets_stops_and_tp1():
    pos = [{"coin": "TAO", "side": "short", "unrealized_pnl_usd": 0.15, "size": 0.05, "tp_all_px": [130.0],
            "tp_dist_pct": -10.8, "sl_dist_pct": 1.2},
           {"coin": "LINK", "side": "short", "unrealized_pnl_usd": 1.48, "size": 3.0, "tp_all_px": [7.0859, 4.5469],
            "tp_dist_pct": -1.3, "sl_dist_pct": 18.5}]
    book = [{"coin": "TAO", "state": "open", "size": 0.2, "tps": [132.02, 130.0]},
            {"coin": "LINK", "state": "open", "size": 3.0, "tps": [7.0859, 5.9, 4.5469]}]
    t = iv.book_text(pos, book)
    assert "2 open trades, 2 shorts" in t and "plus 1.63 dollars" in t
    assert "T P 1 has been hit on Bittensor" in t                     # smaller and TP1's order gone
    assert "Closest to its next target is Chainlink, 1.3 percent away." in t
    assert "Closest to its stop is Bittensor, 1.2 percent away, so keep an eye on it." in t
    assert iv.book_text([], []) == "Your live book has no open trades right now."
    assert "paused" in iv.book_text(pos, book, "PAUSED")


def test_script_is_capped_and_tts_needs_both_keys(monkeypatch):
    assert len(iv.script("x" * 2000, "y")) == iv.MAX_CHARS
    monkeypatch.setenv("ELEVENLABS_API_KEY", "k")
    monkeypatch.delenv("ELEVENLABS_VOICE_ID", raising=False)
    assert not iv.tts_configured()
    monkeypatch.setenv("ELEVENLABS_VOICE_ID", "v")
    assert iv.tts_configured()


def test_tts_posts_to_elevenlabs(monkeypatch):
    monkeypatch.setenv("ELEVENLABS_API_KEY", "k")
    monkeypatch.setenv("ELEVENLABS_VOICE_ID", "voice1")
    seen = {}

    class R:
        content = b"ID3audio"

        def raise_for_status(self):
            pass

    class S:
        def post(self, url, headers, json, timeout):
            seen.update(url=url, headers=headers, json=json)
            return R()
    assert iv.tts("hello", session=S()) == b"ID3audio"
    assert seen["url"].endswith("/text-to-speech/voice1") and seen["headers"]["xi-api-key"] == "k"
    assert seen["json"]["model_id"] == iv.DEFAULT_MODEL


def test_endpoint_needs_login_and_returns_text(monkeypatch):
    import app as appmod
    c = appmod.app.test_client()
    assert c.get("/api/insight").status_code in (401, 403)
    book = {"net": "mainnet", "address": "", "key": "", "tag": "t", "kv": "k", "conf": {}}
    monkeypatch.setattr(appmod, "_book_for_request", lambda net: (book, None))
    monkeypatch.setattr(appmod, "_close_load", lambda *a: {"recs": [{"symbol": "LINK", "direction": "SHORT", "strength": 70}]})
    monkeypatch.setattr(appmod, "_fetch_alert_candles", lambda *a, **k: ([{"open": 100, "close": 98}], None))
    monkeypatch.setattr(appmod, "_kv_book", lambda k: {})
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    d = c.get("/api/insight?audio=1").json
    assert d["tts"] == "phone" and "Chainlink short" in d["text"] and "down 2.0 percent" in d["text"]
