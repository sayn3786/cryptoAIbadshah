"""Read-only signal breakdown: R maths, hit counts, groups, paging, render."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import signal_breakdown as sb                                          # noqa: E402


def _row(ret, status="SL_HIT", hits=0, mfe=None, side="LONG", sym="ETH", conf=70, reason="STOP_LOSS_HIT"):
    t = [{"target_number": k, "target_price": str(100 + 2 * k), "hit_at": "x" if k <= hits else None}
         for k in (1, 2, 3)]
    return {"status": status, "realized_return_pct": None if ret is None else str(ret), "entry_price": "100",
            "entry_fill_price": "100", "stop_loss": "98", "targets": t, "mfe_pct": mfe, "direction": side,
            "symbol": sym, "confidence_score": conf, "timeframe": "4H", "close_reason": reason}


def test_r_and_targets():
    r = _row(1.0, hits=1, reason="STOP_LOSS_HIT")
    assert sb.risk_pct(r) == 2.0 and sb.r_mult(r) == 0.5 and sb.hits(r) == 1 and sb.tp1_r(r) == 1.0
    assert sb.risk_pct({"entry_price": "0", "stop_loss": "1"}) is None


def test_breakdown_explains_small_wins_big_losses():
    rows = [_row(0.5, hits=1, mfe=2.5) for _ in range(6)] + [_row(-2.0, mfe=1.2) for _ in range(4)] + \
           [_row(None, status="CANCELLED", reason="NEVER_FILLED")]
    b = sb.breakdown(rows)
    o = b["overall"]
    assert o["n"] == 10 and o["win_pct"] == 60.0 and o["exp_pct"] == -0.5
    assert b["breakeven_win_pct"] == 80.0 and b["cancelled"] == 1
    assert b["win_hits"][1] == 6 and b["loss_hits"][0] == 4
    assert b["loser_mfe"] == {"known": 4, "half_r": 4, "one_r": 0}
    txt = sb.render_telegram("v53_4h_avg", b)
    assert "break-even win rate at this payoff: 80.0%" in txt and "(thin)" in txt


def test_fetch_pages_until_short_page():
    class R:
        def __init__(self, n):
            self.n = n

        def raise_for_status(self):
            pass

        def json(self):
            return {"items": [{"i": k} for k in range(self.n)]}

    calls = []

    class S:
        def get(self, url, params, timeout, headers=None):
            calls.append(dict(params))
            return R(100 if len(calls) < 3 else 7)
    rows = sb.fetch("https://x.test/", "v53_4h_avg", session=S())
    assert len(rows) == 207 and [c["offset"] for c in calls] == ["0", "100", "200"]
    assert calls[0]["strategy_version"] == "v53_4h_avg" and calls[0]["include_targets"] == "1"
