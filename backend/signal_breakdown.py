"""
Why does a strategy version lose money while winning most trades? A read-only
breakdown of its CLOSED published signals (written Dec 20 2026 for v53_4h_avg:
57.6% wins, expectancy -0.45% per trade).

Reads the app's public read-only history API (APP_URL /api/signals/history,
archived included, targets attached) - no database access, nothing written.
Classification is the weekly report's own (postmortem_report.classify_outcome:
realised-return sign, cancelled never a trade), so the counts match it.

What it shows (description only - it decides nothing):
  1. payoff: avg win vs avg loss (% and R), the break-even win rate
  2. how wins are made: targets hit (1 / 2 / 3); how losses are made
  3. losers that were in profit first (MFE >= 0.5R / 1R before the stop)
  4. stop and TP1 distances (% and R)
  5. by exit reason, side, timeframe, strength band, coin (best / worst)
Buckets under 20 decided trades are marked thin. Trades overlap and coins move
together - fewer real observations than trades.

    python -m signal_breakdown --version v53_4h_avg --telegram
"""
from __future__ import annotations

import os
import sys
from collections import defaultdict
from typing import Callable, Dict, List, Optional, Sequence

from postmortem_report import classify_outcome

TERMINAL = ("TP_HIT", "SL_HIT", "CLOSED", "EXPIRED", "CANCELLED")
PAGE = 100
THIN = 20


def _f(v) -> Optional[float]:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x else None


def fetch(app_url: str, version: str, *, secret: str = "", session=None,
          max_pages: int = 50) -> List[Dict]:
    import requests
    s = session or requests.Session()
    out, off = [], 0
    for _ in range(max_pages):
        params = [("status", st) for st in TERMINAL] + [
            ("strategy_version", version), ("include_archived", "1"), ("include_targets", "1"),
            ("limit", str(PAGE)), ("offset", str(off))]
        r = s.get(f"{app_url.rstrip('/')}/api/signals/history", params=params,
                  headers={"x-cron-secret": secret} if secret else {}, timeout=60)
        r.raise_for_status()
        items = (r.json() or {}).get("items") or []
        out += items
        if len(items) < PAGE:
            break
        off += PAGE
    return out


def risk_pct(r: Dict) -> Optional[float]:
    e, sl = _f(r.get("entry_fill_price")) or _f(r.get("entry_price")), _f(r.get("stop_loss"))
    if not e or sl is None or e <= 0:
        return None
    d = abs(e - sl) / e * 100
    return d if d > 0 else None


def r_mult(r: Dict) -> Optional[float]:
    ret, rk = _f(r.get("realized_return_pct")), risk_pct(r)
    return ret / rk if ret is not None and rk else None


def targets(r: Dict) -> List[Dict]:
    t = r.get("targets") or r.get("tp_targets") or []
    return sorted([x for x in t if isinstance(x, dict)], key=lambda x: int(x.get("target_number") or 0))


def hits(r: Dict) -> int:
    return sum(1 for x in targets(r) if x.get("hit_at"))


def tp1_r(r: Dict) -> Optional[float]:
    t = targets(r)
    e, rk = _f(r.get("entry_fill_price")) or _f(r.get("entry_price")), risk_pct(r)
    p = _f(t[0].get("target_price")) if t else None
    if not t or not e or not rk or p is None:
        return None
    return abs(p - e) / e * 100 / rk


def _avg(xs: Sequence[float]) -> Optional[float]:
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def group(rows: Sequence[Dict]) -> Dict:
    dec = [r for r in rows if classify_outcome(r) in ("win", "loss")]
    w = [r for r in dec if classify_outcome(r) == "win"]
    lo = [r for r in dec if classify_outcome(r) == "loss"]
    rets = [_f(r.get("realized_return_pct")) for r in rows
            if classify_outcome(r) in ("win", "loss", "scratch", "expired")]
    rets = [x for x in rets if x is not None]
    rs = [r_mult(r) for r in dec]
    return {"n": len(dec), "thin": len(dec) < THIN,
            "win_pct": round(100 * len(w) / len(dec), 1) if dec else None,
            "exp_pct": round(sum(rets) / len(rets), 3) if rets else None,
            "avg_win_pct": _avg([_f(r.get("realized_return_pct")) for r in w]),
            "avg_loss_pct": _avg([_f(r.get("realized_return_pct")) for r in lo]),
            "avg_r": _avg(rs), "total_pct": round(sum(rets), 2) if rets else None}


def breakdown(rows: Sequence[Dict]) -> Dict:
    rows = list(rows)
    dec = [r for r in rows if classify_outcome(r) in ("win", "loss")]
    wins = [r for r in dec if classify_outcome(r) == "win"]
    losses = [r for r in dec if classify_outcome(r) == "loss"]
    g = group(rows)
    aw, al = g["avg_win_pct"], g["avg_loss_pct"]
    be = (abs(al) / (aw + abs(al)) * 100) if aw and al else None

    def mfe_r(r):
        m, rk = _f(r.get("mfe_pct")), risk_pct(r)
        return m / rk if m is not None and rk else None
    lm = [mfe_r(r) for r in losses]
    lm_known = [x for x in lm if x is not None]

    def by(key: Callable[[Dict], Optional[str]]) -> Dict[str, Dict]:
        b = defaultdict(list)
        for r in rows:
            k = key(r)
            if k:
                b[k].append(r)
        return {k: group(v) for k, v in sorted(b.items())}

    def band(r):
        s = _f(r.get("confidence_score"))
        return None if s is None else "<62" if s < 62 else "62-69" if s < 70 else "70-79" if s < 80 else "80+"
    coins = {k: v for k, v in by(lambda r: r.get("symbol")).items() if v["n"] >= 8}
    ranked = sorted(coins.items(), key=lambda kv: kv[1]["exp_pct"] if kv[1]["exp_pct"] is not None else 0)
    return {
        "overall": g, "breakeven_win_pct": round(be, 1) if be else None,
        "cancelled": sum(1 for r in rows if classify_outcome(r) == "cancelled"),
        "win_hits": {k: sum(1 for r in wins if hits(r) == k) for k in (0, 1, 2, 3)},
        "loss_hits": {k: sum(1 for r in losses if hits(r) == k) for k in (0, 1, 2, 3)},
        "loser_mfe": {"known": len(lm_known), "half_r": sum(1 for x in lm_known if x >= 0.5),
                      "one_r": sum(1 for x in lm_known if x >= 1.0)},
        "risk_pct": {"wins": _avg([risk_pct(r) for r in wins]), "losses": _avg([risk_pct(r) for r in losses])},
        "tp1_r": _avg([tp1_r(r) for r in dec]),
        "by_reason": by(lambda r: r.get("close_reason")),
        "by_side": by(lambda r: r.get("direction")),
        "by_tf": by(lambda r: r.get("timeframe")),
        "by_strength": by(band),
        "worst": ranked[:5], "best": ranked[-5:][::-1],
    }


def _p(x, d=2, sign=True) -> str:
    return "—" if x is None else (f"{x:+.{d}f}" if sign else f"{x:.{d}f}")


def _g(k: str, v: Dict) -> str:
    return (f"  {k}: {v['n']} · win {_p(v['win_pct'], 1, False)}% · exp {_p(v['exp_pct'], 2)}% · "
            f"avg win {_p(v['avg_win_pct'])}% / loss {_p(v['avg_loss_pct'])}% · {_p(v['avg_r'])}R"
            f"{' (thin)' if v['thin'] else ''}")


def render_telegram(version: str, b: Dict) -> str:
    o = b["overall"]
    L = [f"🔬 Why {version} loses while winning most trades (read-only breakdown)",
         f"{o['n']} decided trades (cancelled {b['cancelled']}) · weekly-report classification · "
         f"buckets < {THIN} marked thin", "",
         "━━ 1. Payoff",
         f"  win {_p(o['win_pct'], 1, False)}% · avg win {_p(o['avg_win_pct'])}% · avg loss {_p(o['avg_loss_pct'])}% · "
         f"avg {_p(o['avg_r'])}R · expectancy {_p(o['exp_pct'], 3)}%",
         f"  break-even win rate at this payoff: {_p(b['breakeven_win_pct'], 1, False)}%", "",
         "━━ 2. How wins and losses are made (targets hit)",
         "  wins:   " + " · ".join(f"{k} TP {v}" for k, v in b["win_hits"].items()),
         "  losses: " + " · ".join(f"{k} TP {v}" for k, v in b["loss_hits"].items()), "",
         "━━ 3. Losers that were in profit first",
         f"  of {b['loser_mfe']['known']} losers with excursion data: {b['loser_mfe']['half_r']} reached +0.5R, "
         f"{b['loser_mfe']['one_r']} reached +1R before the stop", "",
         "━━ 4. Distances",
         f"  stop distance: wins {_p(b['risk_pct']['wins'], 2, False)}% · losses "
         f"{_p(b['risk_pct']['losses'], 2, False)}% · TP1 at {_p(b['tp1_r'], 2, False)}R", "",
         "━━ 5. Splits"]
    for title, key in (("exit reason", "by_reason"), ("side", "by_side"), ("timeframe", "by_tf"),
                       ("strength", "by_strength")):
        L.append(f" {title}:")
        L += [_g(k, v) for k, v in b[key].items()]
    L.append(" worst coins (8+ trades):")
    L += [_g(k, v) for k, v in b["worst"]]
    L.append(" best coins (8+ trades):")
    L += [_g(k, v) for k, v in b["best"]]
    L += ["", "Description only - nothing changed. Any fix is a new strategy version, backtested and "
          "approved first. Trades overlap; coins move together."]
    return "\n".join(L)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="signal_breakdown", description=__doc__.split("\n\n")[0])
    ap.add_argument("--version", default="v53_4h_avg")
    ap.add_argument("--telegram", action="store_true")
    args = ap.parse_args(argv)
    app_url = os.getenv("APP_URL", "")
    if not app_url:
        print("error: APP_URL is needed", file=sys.stderr)
        return 2
    try:
        rows = fetch(app_url, args.version, secret=os.getenv("CRON_SECRET", ""))
    except Exception as exc:                             # noqa: BLE001
        code = getattr(getattr(exc, "response", None), "status_code", None)
        print(f"error: history read failed ({type(exc).__name__} {code})", file=sys.stderr)
        return 1
    if not rows:
        print("no closed signals for that version; nothing sent")
        return 1
    b = breakdown(rows)
    text = render_telegram(args.version, b)
    if args.telegram:
        import entry_exit_compare as ee
        import weekly_report
        try:
            sent = ee.send_parts(ee.split_message(text), weekly_report.send_private)
        except Exception as exc:                         # noqa: BLE001
            sent = False          # never print it: the URL carries the bot token
            print(f"telegram error: {type(exc).__name__}")
        print(f"rows read: {len(rows)}; decided: {b['overall']['n']}; telegram: {'sent' if sent else 'NOT sent'}")
        return 0 if sent else 1
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
