import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import pattern_align as pa                                            # noqa: E402


def _rev(t, st="confirmed", d=None, neck=56.0, **kw):
    d = d or ("bearish" if "top" in t or t == "head_shoulders" else "bullish")
    return {"type": t, "direction": d, "status": st, "confirmed": st == "confirmed", "neckline": neck, **kw}


def _flag(d, st="confirmed"):
    return {"direction": d, "status": st, "break_level": 62.6}


def test_hype_case_forming_1d_and_lower_flag():
    by = {"1D": {"reversal_patterns": [_rev("double_top", "forming"), _rev("double_bottom", "forming", neck=69.8)]},
          "4H": {"flags": [_flag("bearish")]}, "1H": {}}
    s = pa.summarize(by)
    assert s["verdict"]["state"] == "lower_only" and s["verdict"]["direction"] == "down"
    names = [(p["tf"], p["name"], p["status"]) for p in s["patterns"]]
    assert names[0] == ("1D", "double top", "forming") and ("4H", "bear flag", "confirmed") in names


def test_aligned_and_conflicting():
    down = {"1D": {"reversal_patterns": [_rev("double_top")]}, "4H": {"flags": [_flag("bearish")]}}
    assert pa.summarize(down)["verdict"]["state"] == "aligned"
    assert pa.summarize(down)["verdict"]["direction"] == "down"
    against = {"1D": {"reversal_patterns": [_rev("double_top")]}, "1H": {"flags": [_flag("bullish")]}}
    assert pa.summarize(against)["verdict"]["state"] == "conflicting"
    both_1d = {"1D": {"reversal_patterns": [_rev("double_top"), _rev("double_bottom")]}}
    assert pa.summarize(both_1d)["verdict"]["state"] == "conflicting"
    assert pa.summarize({"1D": {}, "4H": {}})["verdict"]["state"] == "none"


def test_spent_failed_and_triangle_direction():
    by = {"1D": {"reversal_patterns": [_rev("double_top", target_reached=True), _rev("double_bottom", "failed")],
                 "triangle_patterns": [{"type": "symmetrical_triangle", "direction": "neutral", "status": "confirmed",
                                        "confirmed": True, "breakout_dir": "up", "break_level": 10}]}}
    s = pa.summarize(by)
    assert [p["name"] for p in s["patterns"]] == ["symmetrical triangle"]
    assert s["verdict"]["direction"] == "up"


def test_endpoint(monkeypatch):
    import app as appmod
    monkeypatch.setattr(appmod, "get_analysis", lambda sym, tf: {
        "1D": {"reversal_patterns": [_rev("double_top")], "signal": {"direction": "SHORT", "strength": 64}},
        "4H": {"flags": [_flag("bearish")]}, "1H": {}}[tf])
    monkeypatch.setattr(appmod, "_with_tracked_patterns", lambda s, tf, d: d)
    c = appmod.app.test_client()
    d = c.get("/api/pattern-align/BTC").json
    assert d["verdict"]["state"] == "aligned" and d["signals"]["1D"] == {"direction": "SHORT", "strength": 64}
    assert c.get("/api/pattern-align/NOPE").status_code == 404
