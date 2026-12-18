"""
Does the live 1D engine work on stocks? A pre-registered test (written Dec 18
2026, before any data was fetched) for Hyperliquid's HIP-3 stock perps.

Why: trade.xyz lists NVDA, TSLA and a Nasdaq-100 perp (XYZ100) on Hyperliquid.
Before any trading code is touched: do the 1D signals carry over to stocks?

THE DATA    daily candles (split-adjusted), Yahoo Finance, Stooq if Yahoo fails:
              NVDA, TSLA, QQQ (Nasdaq-100 ETF: real volume, tracks XYZ100)
            stock candles = trading days only (no weekends), so "20 days" here
            is 20 trading days (~4 weeks). No Fear & Greed (crypto sentiment).

THE TRADES  the live 1D generate_signal on each close (tao_case_1d_test path,
            no F&G); LONG 62+ and SHORT 62+, one per symbol per direction per
            20 bars; 1:1 at 1.5 x 1D ATR(14), max 20 bars, stop first.
            GAP-AWARE: a bar that OPENS through the stop fills at the open
            (overnight / weekend gaps lose more than 1R); one that opens
            through the target still pays +1R (no windfall credited).
            Costs 0.20% round trip (HIP-3 taker ~0.09% a side + slippage);
            funding not modelled.

BASELINE    the same trade, same direction, entered on EVERY bar (no signal):
            stocks drift up, so a LONG avg above zero alone proves nothing.

ERAS        A: before 2016-01-01   B: 2016 -> now   (pooled over the 3 symbols)

THE RULE (fixed before the run), per direction:
            holds if, in BOTH eras: 30+ trades, avg R > 0 after costs, AND
            avg R > the every-bar baseline's avg R.
            Per-symbol rows are context only - never the verdict.

Run (CI only - stock data is not reachable from the dev sandbox):
    python -m stock_1d_test --telegram
"""
from __future__ import annotations

import csv
import io
import sys
import time
from datetime import datetime, timezone
from typing import Callable, Dict, List, Optional, Sequence

import dxy_filter_test as dx
import reversal_1d_test as rv
import tao_case_1d_test as tc

DAY_MS = rv.DAY_MS
FLOOR = 62.0
COOLDOWN = 20
HOLD = 20
ATR_MULT = 1.5
COST = 0.0020
MIN_N = 30
ERA_SPLIT = int(datetime(2016, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
SYMBOLS = {"NVDA": "NVDA", "TSLA": "TSLA", "QQQ": "QQQ (Nasdaq-100)"}
UA = {"User-Agent": "Mozilla/5.0 (backtest)"}


# ── data ────────────────────────────────────────────────────────────────────
def _yahoo(sym: str, session) -> List[Dict]:
    r = session.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}",
                    # explicit dates: range=max silently returns MONTHLY bars
                    params={"period1": 0, "period2": int(time.time()), "interval": "1d"},
                    headers=UA, timeout=30)
    r.raise_for_status()
    res = ((r.json() or {}).get("chart") or {}).get("result") or []
    if not res:
        return []
    ts = res[0].get("timestamp") or []
    q = ((res[0].get("indicators") or {}).get("quote") or [{}])[0]
    out = []
    for k, t in enumerate(ts):
        try:
            o, h, lo, c = (float(q[f][k]) for f in ("open", "high", "low", "close"))
        except (TypeError, KeyError, IndexError, ValueError):
            continue
        out.append({"timestamp": int(t) * 1000 // DAY_MS * DAY_MS, "open": o, "high": h, "low": lo,
                    "close": c, "volume": float((q.get("volume") or [0] * len(ts))[k] or 0)})
    return out


def _stooq(sym: str, session) -> List[Dict]:
    r = session.get("https://stooq.com/q/d/l/", params={"s": f"{sym.lower()}.us", "i": "d"},
                    headers=UA, timeout=30)
    r.raise_for_status()
    out = []
    for row in csv.DictReader(io.StringIO(r.text)):
        try:
            d = datetime.strptime(row["Date"], "%Y-%m-%d").replace(tzinfo=timezone.utc)
            out.append({"timestamp": int(d.timestamp() * 1000), "open": float(row["Open"]),
                        "high": float(row["High"]), "low": float(row["Low"]),
                        "close": float(row["Close"]), "volume": float(row.get("Volume") or 0)})
        except (KeyError, TypeError, ValueError):
            continue
    return out


def clean(rows: Sequence[Dict]) -> List[Dict]:
    """Sorted, one candle per day, no zero / broken bars; [] unless it is DAILY data."""
    by_day = {}
    for c in rows:
        if min(c["open"], c["high"], c["low"], c["close"]) > 0 and c["high"] >= c["low"]:
            by_day[c["timestamp"]] = c
    out = [by_day[k] for k in sorted(by_day)]
    gaps = sorted(b["timestamp"] - a["timestamp"] for a, b in zip(out, out[1:]))
    if gaps and gaps[len(gaps) // 2] > 4 * DAY_MS:      # weekly / monthly bars
        return []
    return out


def fetch(sym: str, session=None, log=print):
    """(candles, source name); ([], None) if neither source has enough history."""
    import requests
    s = session or requests.Session()
    for name, fn in (("yahoo", _yahoo), ("stooq", _stooq)):
        try:
            rows = clean(fn(sym, s))
        except Exception as exc:                         # noqa: BLE001
            log(f"  {sym}: {name} failed ({type(exc).__name__})")
            continue
        if len(rows) > rv.LOOKBACK + HOLD:
            log(f"  {sym}: {len(rows)} daily candles ({name})")
            return rows, name
        log(f"  {sym}: {name} gave {len(rows)} usable daily candles")
    return [], None


# ── trades ──────────────────────────────────────────────────────────────────
def walk(direction: str, entry: float, atr: float, after: Sequence[Dict]) -> Optional[Dict]:
    """1:1 at 1.5 ATR, max HOLD bars, stop first; gaps through the stop fill at the open."""
    sgn = 1 if direction == "LONG" else -1
    risk = ATR_MULT * atr
    stop, tgt = entry - sgn * risk, entry + sgn * risk
    cost_r = COST * entry / risk
    for c in after[:HOLD]:
        o, hi, lo = float(c["open"]), float(c["high"]), float(c["low"])
        if (o <= stop) if sgn > 0 else (o >= stop):
            return {"r": sgn * (o - entry) / risk - cost_r, "win": False, "how": "gap stop"}
        if (lo <= stop) if sgn > 0 else (hi >= stop):
            return {"r": -1 - cost_r, "win": False, "how": "stop"}
        if ((o >= tgt) or (hi >= tgt)) if sgn > 0 else ((o <= tgt) or (lo <= tgt)):
            return {"r": 1 - cost_r, "win": True, "how": "target"}
    if len(after) < HOLD:
        return None                                      # still running: not counted
    r = sgn * (float(after[HOLD - 1]["close"]) - entry) / risk - cost_r
    return {"r": r, "win": r > 0, "how": "time"}


def scan(daily: Sequence[Dict], sym: str, *, signal_fn: Callable = tc.signal_at) -> Dict[str, List[Dict]]:
    """Signal trades (with cooldown) and every-bar baseline trades, both directions."""
    sig, base, last = [], [], {}
    for i in range(rv.LOOKBACK - 1, len(daily) - 1):
        window = list(daily[i - rv.LOOKBACK + 1:i + 1])
        atr = rv._atr(window)
        if not atr:
            continue
        ts, entry, after = int(window[-1]["timestamp"]), float(window[-1]["close"]), daily[i + 1:]
        for d in ("LONG", "SHORT"):
            t = walk(d, entry, atr, after)
            if t:
                base.append({**t, "ts": ts, "direction": d, "sym": sym})
        s = signal_fn(window, sym, None) or {}
        d = s.get("direction")
        if d in ("LONG", "SHORT") and float(s.get("strength") or 0) >= FLOOR \
                and i - last.get(d, -10 ** 9) >= COOLDOWN:
            t = walk(d, entry, atr, after)
            if t:
                last[d] = i
                sig.append({**t, "ts": ts, "direction": d, "sym": sym,
                            "strength": float(s.get("strength") or 0)})
    return {"signal": sig, "base": base}


# ── verdict ─────────────────────────────────────────────────────────────────
def judge(sig: Sequence[Dict], base: Sequence[Dict]) -> Dict:
    s, b = dx._st(sig), dx._st(base)
    ok = bool(s["n"] >= MIN_N and b["n"] and s["avg_r"] > 0 and s["avg_r"] > b["avg_r"])
    return {"sig": s, "base": b, "pass": ok,
            "gaps": sum(1 for e in sig if e["how"] == "gap stop")}


def summarize(sig: Sequence[Dict], base: Sequence[Dict], syms: Sequence[str]) -> Dict:
    out = {}
    for d in ("LONG", "SHORT"):
        eras = {}
        for k, f in (("A", lambda e: e["ts"] < ERA_SPLIT), ("B", lambda e: e["ts"] >= ERA_SPLIT)):
            eras[k] = judge([e for e in sig if e["direction"] == d and f(e)],
                            [e for e in base if e["direction"] == d and f(e)])
        per = {sy: judge([e for e in sig if e["direction"] == d and e["sym"] == sy],
                         [e for e in base if e["direction"] == d and e["sym"] == sy]) for sy in syms}
        out[d] = {"A": eras["A"], "B": eras["B"], "holds": eras["A"]["pass"] and eras["B"]["pass"],
                  "per": per}
    return out


def render_telegram(res: Dict) -> str:
    s = res["summary"]
    L = ["📈 1D engine on stocks - NVDA, TSLA, Nasdaq-100 (pre-registered)",
         "HIP-3 check · daily candles (trading days) · 1D LONG / SHORT 62+ · 20-bar cooldown · "
         "1:1 at 1.5 × ATR · max 20 bars · gap-aware stops · 0.20% costs · no F&G · baseline = "
         "same trade entered on every bar",
         "Data: " + " · ".join(f"{SYMBOLS.get(k, k)} {v['n']} days from {v['from']} ({v['src']})"
                               for k, v in res["data"].items()), ""]
    for d in ("LONG", "SHORT"):
        x = s[d]
        L.append(f"━━ {d}s: {'✅ HOLDS' if x['holds'] else '❌ does not hold'}")
        for k, nm in (("A", "before 2016"), ("B", "2016 → now")):
            e = x[k]
            L.append(f"  {nm}: {'✅' if e['pass'] else '❌'} signal {dx._s(e['sig'])} · total "
                     f"{e['sig']['total_r']:+.1f}R | every bar {dx._s(e['base'])} · gap stops {e['gaps']}")
        for sy, e in x["per"].items():
            L.append(f"  {SYMBOLS.get(sy, sy)}: signal {dx._s(e['sig'])} | every bar "
                     f"{'none' if not e['base']['n'] else format(e['base']['avg_r'], '+.3f') + 'R'}")
        L.append("")
    held = [d for d in ("LONG", "SHORT") if s[d]["holds"]]
    L.append("Verdict — 1D engine on stocks: " + (f"{' and '.join(held)} HOLD ✅ (next: paper-trade "
             "before any real order)" if held else "does not hold ❌ (keep the bot crypto-only)"))
    L.append(f"Rule fixed before the run, per direction: {MIN_N}+ trades, avg R > 0 after costs AND > the "
             "every-bar baseline, in BOTH eras (pooled over the 3 symbols). Per-symbol rows are context. "
             "3 related symbols - far fewer independent observations than trades.")
    return "\n".join(L)


def run(daily_by_sym: Dict[str, List[Dict]], *, log=print, **kw) -> Dict:
    sig, base = [], []
    for sym, daily in daily_by_sym.items():
        got = scan(daily, sym, **kw)
        sig += got["signal"]
        base += got["base"]
        log(f"  {sym}: scanned")                         # no results in the public log
    return {"events": len(sig), "summary": summarize(sig, base, list(daily_by_sym)),
            "symbols": list(daily_by_sym)}


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="stock_1d_test", description=__doc__.split("\n\n")[0])
    ap.add_argument("--telegram", action="store_true")
    args = ap.parse_args(argv)
    import entry_exit_compare as ee
    log = lambda m: print(m, file=sys.stderr)          # noqa: E731
    daily, data = {}, {}
    for sym in SYMBOLS:
        rows, src = fetch(sym, log=log)
        if rows:
            daily[sym] = rows
            data[sym] = {"n": len(rows), "src": src,
                         "from": datetime.fromtimestamp(rows[0]["timestamp"] / 1000, timezone.utc).strftime("%Y")}
    if len(daily) < len(SYMBOLS):
        print(f"stock data unavailable for {len(SYMBOLS) - len(daily)} symbol(s); nothing sent")
        return 1
    res = run(daily, log=log)
    res["data"] = data
    text = render_telegram(res)
    if args.telegram:
        import weekly_report
        try:
            sent = ee.send_parts(ee.split_message(text), weekly_report.send_private)
        except Exception as exc:                         # noqa: BLE001
            sent = False          # never print it: the URL carries the bot token
            print(f"telegram error: {type(exc).__name__}")
        print(f"events: {res['events']}; symbols replayed: {len(res['symbols'])}; "
              f"telegram: {'sent' if sent else 'NOT sent'}")
        return 0 if sent else 1
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
