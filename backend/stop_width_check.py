"""
Do the 1D picks' losers have wider stops? A read-only check (written Dec 21
2026, after the published-picks record showed 1D at 66.9% wins but -0.67% a
trade, with an average loss of -9.45% against an average win of +3.67%, while
the R-based tracker read it about flat at +0.01R).

A % record weights a trade by how far its stop is; an R record weights every
trade the same. If losers carry wider stops, the % view looks much worse than
the R view, and only a book sized by a fixed notional pays that. The live 1D
Hyperliquid book sizes by risk (hl_1d.size_for: a fixed $ loss at the stop),
so it pays R, not %.

From the dashboard's tracker (/api/signals/tracker, the same rows the record
reads): decided 1D picks (target / stop / closed), with 1W and BW alongside.
Per timeframe:
  * stop width (entry -> ORIGINAL stop, %) of winners vs losers (median, mean)
  * the same trades in % and in R (avg, total, PF)
  * three equal-count stop-width buckets: win %, avg %, avg R
  * losses past the stop: how many lost more than 1.1R (gaps / slippage)
  * the biggest % losses, each with its stop width and R
Description only - a split found here was looked for AFTER the record was
read, so it is a question for a forward test, never a rule by itself. Results
go to the private Telegram only; the log shows counts.

    APP_URL=... CRON_SECRET=... python -m stop_width_check --telegram
"""
from __future__ import annotations

import argparse
import statistics
import sys
from typing import Dict, List, Optional, Sequence

from signal_breakdown import _f
from weekly_picks_record import DECIDED, _ret

TFS = ("1D", "BW", "1W")
PAST_STOP_R = -1.1


def _pf(xs: Sequence[float]) -> Optional[float]:
    w, l = sum(x for x in xs if x > 0), -sum(x for x in xs if x < 0)
    return round(w / l, 2) if l > 0 else None


def width_pct(r: Dict) -> Optional[float]:
    """Entry -> ORIGINAL stop, %. The tracker view names them `entry` and
    `original_stop` (its `stop_loss` is where the stop sits NOW - at entry once
    TP1 moved it); the raw signal rows name them entry_price / stop_loss."""
    e = _f(r.get("entry_fill_price")) or _f(r.get("entry")) or _f(r.get("entry_price"))
    sl = _f(r.get("original_stop"))
    if sl is None and "original_stop" not in r:
        sl = _f(r.get("stop_loss"))
    if not e or sl is None or e <= 0:
        return None
    d = abs(e - sl) / e * 100
    return d if d > 0 else None


def rows_for(closed: Sequence[Dict], tf: str) -> List[Dict]:
    out = []
    for r in closed:
        if str(r.get("timeframe") or "") != tf or r.get("status") not in DECIDED:
            continue
        ret, w = _ret(r), width_pct(r)
        if ret is None or w is None:
            continue
        rm = ret / w
        out.append({"symbol": str(r.get("symbol") or "").upper(),
                    "direction": r.get("direction"), "ret": ret, "width": w, "r": rm})
    return out


def _stats(rows: Sequence[Dict]) -> Dict:
    if not rows:
        return {"n": 0}
    rets, rs = [x["ret"] for x in rows], [x["r"] for x in rows]
    return {"n": len(rows), "win_pct": round(100 * sum(x > 0 for x in rets) / len(rows), 1),
            "avg_pct": round(sum(rets) / len(rows), 2), "avg_r": round(sum(rs) / len(rows), 3),
            "sum_pct": round(sum(rets), 1), "sum_r": round(sum(rs), 1),
            "pf_pct": _pf(rets), "pf_r": _pf(rs)}


def _width(rows: Sequence[Dict]) -> Dict:
    ws = [x["width"] for x in rows]
    return {"n": len(ws), "median": round(statistics.median(ws), 2) if ws else None,
            "mean": round(sum(ws) / len(ws), 2) if ws else None}


def buckets(rows: Sequence[Dict], k: int = 3) -> List[Dict]:
    srt = sorted(rows, key=lambda x: x["width"])
    if len(srt) < k:
        return []
    out = []
    for i in range(k):
        part = srt[i * len(srt) // k:(i + 1) * len(srt) // k]
        out.append({"lo": round(part[0]["width"], 2), "hi": round(part[-1]["width"], 2),
                    **_stats(part)})
    return out


def analyse(closed: Sequence[Dict]) -> Dict[str, Dict]:
    res = {}
    for tf in TFS:
        rows = rows_for(closed, tf)
        wins = [x for x in rows if x["ret"] > 0]
        losses = [x for x in rows if x["ret"] < 0]
        res[tf] = {"all": _stats(rows), "w_win": _width(wins), "w_loss": _width(losses),
                   "buckets": buckets(rows),
                   "past_stop": sum(1 for x in losses if x["r"] < PAST_STOP_R),
                   "losses": len(losses),
                   "worst": sorted(losses, key=lambda x: x["ret"])[:5]}
    return res


def render_telegram(res: Dict[str, Dict]) -> str:
    lines = ["📏 Stop width vs result: published picks (read-only)",
             "From the dashboard's tracker. Width = entry → ORIGINAL stop. "
             "% weights a trade by its stop width, R weights every trade the same. "
             "The live 1D HL book sizes by risk, so it pays R."]
    for tf in TFS:
        r = res[tf]
        a = r["all"]
        lines += ["", f"━━ {tf}"]
        if not a.get("n"):
            lines.append("  no decided trades with a stop")
            continue
        lines += [f"  {a['n']} decided · win {a['win_pct']}%",
                  f"  in %: avg {a['avg_pct']:+.2f}% · total {a['sum_pct']:+.1f}% · PF {a['pf_pct']}",
                  f"  in R: avg {a['avg_r']:+.3f}R · total {a['sum_r']:+.1f}R · PF {a['pf_r']}",
                  f"  stop width: winners median {r['w_win']['median']}% (mean {r['w_win']['mean']}%) · "
                  f"losers median {r['w_loss']['median']}% (mean {r['w_loss']['mean']}%)",
                  f"  losses past the stop (< {PAST_STOP_R}R): {r['past_stop']} of {r['losses']}"]
        if r["buckets"]:
            lines.append("  by stop width (equal thirds):")
            for b in r["buckets"]:
                lines.append(f"    {b['lo']}-{b['hi']}%: {b['n']} · win {b['win_pct']}% · "
                             f"avg {b['avg_pct']:+.2f}% · {b['avg_r']:+.3f}R"
                             + (" (thin)" if b["n"] < 20 else ""))
        if r["worst"]:
            lines.append("  biggest % losses: " + " · ".join(
                f"{x['symbol']} {x['ret']:+.1f}% (stop {x['width']:.1f}%, {x['r']:+.2f}R)"
                for x in r["worst"]))
    lines += ["", "Description only: any split here was found after reading the record - "
                  "a question for a forward test, not a rule. Nothing changed."]
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="stop_width_check", description=__doc__.split("\n\n")[0])
    ap.add_argument("--days", type=int, default=365)
    ap.add_argument("--telegram", action="store_true")
    args = ap.parse_args(argv)
    import weekly_picks_record as wp
    closed = wp.fetch(args.days)
    res = analyse(closed)
    dec = {tf: sum(1 for r in closed if str(r.get("timeframe") or "") == tf
                   and r.get("status") in DECIDED and _ret(r) is not None) for tf in TFS}
    print("closed rows: " + str(len(closed)) + "; decided / with a stop: "
          + ", ".join(f"{tf} {dec[tf]}/{res[tf]['all'].get('n', 0)}" for tf in TFS))
    if args.telegram:
        # Public repo, public Actions log: results go to the private chat only.
        import weekly_report
        try:
            sent = bool(weekly_report.send_private(render_telegram(res)))
        except Exception as exc:                         # noqa: BLE001
            sent = False          # never print it: the URL carries the bot token
            print(f"telegram error: {type(exc).__name__}")
        print(f"telegram: {'sent' if sent else 'NOT sent'}")
        return 0 if sent else 1
    print(render_telegram(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
