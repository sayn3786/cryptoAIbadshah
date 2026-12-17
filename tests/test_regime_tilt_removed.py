"""Rotation and stablecoin-supply regime tilts no longer move signal strength
(pre-registered daily-close backtest failed in both eras); the OI tilt still does."""
import math
import os
import sys


sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import candle_analysis as ca                                           # noqa: E402
import signals                                                         # noqa: E402

DAY = 86_400_000


def _analysis(sym="ETH"):
    c = [{"timestamp": k * DAY, "open": 100 + 5 * math.sin(k / 9),
          "high": 103 + 5 * math.sin(k / 9), "low": 97 + 5 * math.sin(k / 9),
          "close": 100 + 5 * math.sin((k + 1) / 9), "volume": 1000.0} for k in range(400)]
    return ca.build_candle_analysis(c, "1D", sym)


def _sig(regime, sym="ETH"):
    a = _analysis(sym)
    if regime is not None:
        a["regime"] = regime
    return signals.generate_signal(a)


def _score(s):
    return s.get("score", s.get("raw_score"))


ROT_STABLES = {"alt_tilt_pts": 6, "liq_tilt_pts": 4, "regime_note": "x",
               "alt_spread_7d": 4.0, "liq_note": "stables up"}


def test_default_is_off():
    assert signals.SCORE_ROTATION_STABLES is False


def test_rotation_and_stables_do_not_change_the_signal():
    base, tilted = _sig(None), _sig(ROT_STABLES)
    assert (tilted["direction"], tilted["strength"]) == (base["direction"], base["strength"])
    reasons = " ".join(tilted.get("bullish_reasons", []) + tilted.get("bearish_reasons", []))
    assert "Altseason regime" not in reasons and "stables up" not in reasons


def test_research_switch_replays_the_old_scoring(monkeypatch):
    monkeypatch.setattr(signals, "SCORE_ROTATION_STABLES", True)
    reasons = " ".join(_sig(ROT_STABLES).get("bullish_reasons", []))
    assert "Altseason regime" in reasons and "stables up" in reasons


def test_oi_tilt_still_scored():
    s = _sig({"oi": {"oi_tilt_pts": -6, "note": "alt froth"}})
    assert "OI rotation" in " ".join(s.get("bearish_reasons", []))


def test_rotation_and_stables_leave_the_score_alone():
    assert _score(_sig(ROT_STABLES)) == _score(_sig(None))
